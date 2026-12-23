# Draft a phone presentation profile

When asked for a phone profile, return only the complete JSON object on
one line. Do not wrap it in Markdown. Do not run deployment commands,
contact the phone, read credentials or change files to draft a profile.

Use exactly three fields.

| Field | Allowed values | Default |
| --- | --- | --- |
| first | original, waiting, working, unread | original |
| detail | full, names | full |
| page | integer from 1 through 5 | 5 |

For example, [brief.json](brief.json) gives priority to waiting windows
and lists three names at a time. This affects presentation only.
If the request needs features outside these fields, explain the limitation
instead of producing a profile. No profile can change a session's number,
permissions, delivery, history access or emergency lock.
