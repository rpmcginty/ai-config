# Workstreams dashboard

The tables below are live Dataview and Tasks queries over the handoff files.
The `PRs` and `flags` columns come from the last `ws.py index` run; its time is in each row's `checked` value.

## Needs you

```dataview
TABLE WITHOUT ID file.link AS "Workstream", flags AS "Flags", next AS "Next", pr_summary AS "PRs", checked AS "Checked"
FROM "{{VAULT_PATH}}"
WHERE status = "open" AND flags AND length(flags) > 0
SORT updated ASC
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
group by filename
```

## Moved into repos

```dataview
TABLE WITHOUT ID file.link AS "Workstream", moved_to AS "Handoff now at", status AS "Status"
FROM "{{VAULT_PATH}}"
WHERE moved_to
```
