# custos backup and restore

`custos-backup` dumps the custos database every night at 02:50 (Europe/Amsterdam) into a
restic repository on TrueNAS (`backup-pool-2/custos`). The uploaded score files are in the
database, so the dump and the restore include them. Kubeconfig:
`--kubeconfig ~/.kube/talos-config`.

## Back up now (and before a release that changes the schema)

```bash
kubectl -n custos create job --from=cronjob/custos-backup backup-$(date +%Y%m%d-%H%M)
kubectl -n custos logs job/backup-<...> -c restic
```

Before a schema change, tag that snapshot so retention never removes it: run
`restic tag --add keep <snapshot-id>` in a pod with the repository mounted (the restore
Job's `fetch` container command can be replaced by it).

## Restore

1. Commit `replicas: 0` in `../custos/deployment.yaml`, push, and
   `flux reconcile kustomization apps-custos --with-source`: nothing writes any more.
2. Choose the snapshot (`latest` by default) in `restore-job.yaml`, then
   `kubectl -n custos apply -f restore-job.yaml` and follow
   `kubectl -n custos logs job/custos-restore -c restore`.
3. `kubectl -n custos delete job custos-restore`, commit `replicas: 1` again, reconcile,
   and check the counts in the app.

The restore Job is a one-off, applied by hand on purpose: it is not part of the
kustomization, so Flux never runs it.
