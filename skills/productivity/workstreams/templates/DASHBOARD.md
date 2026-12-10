# Workstreams dashboard

The tables below are live Dataview and Tasks queries over the handoff files.
The `PRs` and `flags` columns come from the last `ws.py index` run; its time is at the top of `INDEX.md`.

## Needs you

```dataview
TABLE WITHOUT ID file.link AS "Workstream", flags AS "Flags", next AS "Next", pr_summary AS "PRs"
FROM "{{VAULT_PATH}}"
WHERE status = "open" AND flags AND length(flags) > 0
SORT updated ASC
```

## Proposed

Created by the nightly run from recent sessions. Change `status` to `open` to accept one, or to `dismissed` to reject it.

```dataview
TABLE WITHOUT ID file.link AS "Workstream", updated AS "Proposed", repos AS "Repos", next AS "Next", flags AS "Flags"
FROM "{{VAULT_PATH}}"
WHERE status = "proposed"
SORT updated DESC
```

## Open workstreams

```dataview
TABLE WITHOUT ID file.link AS "Workstream", (date(today) - date(updated)).days AS "Days idle", host AS "Last host", next AS "Next", pr_summary AS "PRs"
FROM "{{VAULT_PATH}}"
WHERE status = "open" AND !moved_to
SORT updated ASC
```

## Parked

```dataview
TABLE WITHOUT ID file.link AS "Workstream", updated AS "Updated", next AS "Next"
FROM "{{VAULT_PATH}}"
WHERE status = "parked"
SORT updated ASC
```

## Open next steps

```tasks
not done
path includes {{VAULT_PATH}}
path does not include {{VAULT_PATH}}/hosts
filter by function !['proposed', 'dismissed'].includes(task.file.property('status'))
group by filename
```

## Moved into repos

```dataview
TABLE WITHOUT ID file.link AS "Workstream", moved_to AS "Handoff now at", status AS "Status"
FROM "{{VAULT_PATH}}"
WHERE moved_to AND status != "dismissed"
```
