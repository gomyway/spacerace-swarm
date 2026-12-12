# Hosting the autopilot on Azure

Durable Intelligence runs only per-asset site/flight programs. The company-level autopilot needs a host;
this runs it in one always-on Azure container instead of `sky`.

**Only one live autopilot per company.** `data/autopilot/state.json` (once-only `fired`) is per host. Stop sky's
`spacerace-autopilot` (or `touch data/STOP` there) before setting `ARM=1` here, or both fire the same step.

```sh
az group create -n spacerace -l westus2
az acr create -g spacerace -n <acr> --sku Basic && az acr build -r <acr> -t autopilot:1 -f deploy/azure/Dockerfile .
az storage account create -g spacerace -n <sa> --sku Standard_LRS
az storage share create --account-name <sa> -n apdata
az containerapp env create -g spacerace -n sr-env -l westus2
az containerapp env storage set -g spacerace -n sr-env --storage-name apdata --azure-file-account-name <sa> \
  --azure-file-account-key <key> --azure-file-share-name apdata --access-mode ReadWrite
az containerapp create -g spacerace -n autopilot --environment sr-env --image <acr>.azurecr.io/autopilot:1 \
  --registry-server <acr>.azurecr.io --min-replicas 1 --max-replicas 1 \
  --secrets token=<SPACERACE_API_TOKEN> --env-vars SPACERACE_API_TOKEN=secretref:token
# then mount apdata at /app/data (containerapp update --yaml), and only when sky is stopped:
az containerapp update -g spacerace -n autopilot --set-env-vars ARM=1 AUTO_PAID=1 SPACERACE_HOLD=0
```

- `max-replicas 1`: never two copies.
- Unarmed (default): free reads and the guard's protective stows only. HOLD on, STOP present.
- `approvals.json` lives on the share (`/app/data/approvals.json`); copy Leo's from sky.
- Kill switch: `az containerapp update ... --set-env-vars ARM=0` (restarts with STOP) or scale to 0.
