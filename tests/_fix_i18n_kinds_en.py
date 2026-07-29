# -*- coding: utf-8 -*-
import io, json
p = r"frontend/messages/en.json"
anchor = '                                       "tabs":  {\r\n                                                  "accounts":  "Accounts",\r\n                                                  "logs":  "Diff Logs"\r\n                                                },\r\n'
ins = '                                       "kinds":  {\r\n                                                   "all":  "All Types",\r\n                                                   "phantom_position":  "Phantom Position",\r\n                                                   "missing_position":  "Missing Position",\r\n                                                   "amount_mismatch":  "Amount Mismatch",\r\n                                                   "side_mismatch":  "Side Mismatch",\r\n                                                   "phantom_order":  "Phantom Order",\r\n                                                   "missing_order":  "Missing Order",\r\n                                                   "mismatch":  "Data Mismatch",\r\n                                                   "untracked":  "Untracked Position",\r\n                                                   "closed_not_synced":  "Closed Not Synced"\r\n                                                 },\r\n                                       "resolutions":  {\r\n                                                         "marked_closed":  { "label":  "Marked Closed" },\r\n                                                         "amount_updated":  { "label":  "Amount Updated" },\r\n                                                         "taken_over":  { "label":  "Taken Over" },\r\n                                                         "skipped":  { "label":  "Skipped" }\r\n                                                       },\r\n'
s = io.open(p, encoding="utf-8", newline="").read()
assert anchor in s, "anchor not found"
s = s.replace(anchor, anchor + ins, 1)
io.open(p, "w", encoding="utf-8", newline="").write(s)
json.loads(io.open(p, encoding="utf-8").read())
print(p, "OK")
