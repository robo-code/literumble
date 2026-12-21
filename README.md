=== Literumble ===

Hosted at https://rumble.robowiki.net/

Supports online calculation of scores, as well as batch-calculation of more expensive score methods which are O(N)+ to number of participants.

For latest news check http://robowiki.net/wiki/LiteRumble

Uploading results
-----------------

A RoboRumble client uploads one result per request with a POST to `/UploadedResults`. The body is the result as `key=value` pairs joined by `&`, and the answer has a line starting with `OK` when the server has handled the result. A line `[BotA,BotB]` is a battle the server wants run next.

A client can also send up to 100 results in one POST to `/UploadedResultsBatch`, one result per line in the same format. The answer has a line `<n>: <message>` for the n-th result, counted from 1, with the message `/UploadedResults` gives for it, and a line `[BotA,BotB]` for each battle the server wants run next. An empty request gets HTTP 400, and one with more than 100 results gets HTTP 413 without any of them being handled.
