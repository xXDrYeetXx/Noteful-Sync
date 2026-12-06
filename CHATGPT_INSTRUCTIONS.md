# ChatGPT-specific setup (optional)

Use the [provider-neutral instruction template](AI_INSTRUCTIONS.md) as the
starting point. ChatGPT is the assistant originally used to test this project;
other compatible assistants do not require this page.

Connect Google Drive in ChatGPT, then paste the template with your own private
file IDs into custom or project instructions. Where the following connector
operation and options are available, append this provider-specific addendum:

```text
For Noteful retrieval, use mcp__Google_Drive__fetch when available. If tool discovery is required, search for that exact operation name once. Do not perform exploratory searches for download, media, read, or other operations.

Retrieve latest-two.png with download_raw_file=true and include_base64=true. If the operation requires a URL, construct it directly from the permanent file ID.
```

Connector operation names and availability can change. If these options are
unavailable, use the equivalent raw-file retrieval method in the general
template. Verify visual access and freshness before reviewing handwritten work.
Never publish filled-in file IDs or share private notebook artifacts publicly.
