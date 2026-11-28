---
title: Incident runbook for the ERP platform
groups: [engineering]
owner: engineering
---
## On-call and escalation
The ERP on-call engineer acknowledges an alert within 5 minutes. If the outage lasts longer than 15 minutes, the on-call engineer escalates to the platform lead and posts a notice on the status page.

## Restart order
Restart the services in this order: first the queue worker, then the API service, then the reporting service. Restarting the API before the queue worker loses in-flight orders.

## Database failover
If the primary database does not respond, run make failover-erp from the operations repository. The failover takes about four minutes; afterwards check the replication lag dashboard.
