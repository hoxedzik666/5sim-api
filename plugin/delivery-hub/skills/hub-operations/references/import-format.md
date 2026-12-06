# Bulk import format

Stock → Import accepts one JSON file: a list of objects, at most 1000 rows. Either all rows are added
or none (the first invalid row is reported as `rows[<index>].<field>`).

```json
[
  {"label": "v1.4 #1", "key_asc": "-----BEGIN PGP PRIVATE KEY BLOCK-----\n...\n-----END PGP PRIVATE KEY BLOCK-----", "password": "…", "files_url": "https://files.example.com/app-v1.4.tar.gpg"},
  {"label": "v1.4 #2", "key_asc": "…", "password": "…", "files_url": ""}
]
```

Field rules:

| Field | Rule |
|---|---|
| `label` | required, up to 120 characters; shown in the panel, never to buyers |
| `key_asc` | required, ASCII-armoured PGP key block (public or private), up to 64 KiB |
| `password` | optional, up to 500 characters |
| `files_url` | optional, `http(s)://` address, up to 500 characters |

Building the file: help the owner write a small local script that reads `*.asc` files and a
password list from their own disk and writes the JSON file locally. Do not ask them to paste keys
or passwords into the conversation, and delete the JSON file after the import.

Example (bash + jq, run by the owner on their machine):

```bash
# keys/*.asc and passwords.txt (one password per line, same order as `ls keys/*.asc`)
paste -d '\t' <(ls keys/*.asc) passwords.txt | while IFS=$'\t' read -r key pass; do
  jq -n --arg label "$(basename "$key" .asc)" --rawfile key_asc "$key" --arg password "$pass" \
        '{label: $label, key_asc: $key_asc, password: $password, files_url: ""}'
done | jq -s . > bundles.json
```
