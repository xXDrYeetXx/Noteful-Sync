# Noteful-Sync: Noteful → AI assistants
An experimental, self-hosted bridge for reviewing handwritten work with an AI
assistant without a Mac, manual screenshots, or repeated notebook exports.

Noteful on iPad automatically backs up native .noteful files to Google Drive.
A Linux worker pulls verified native revisions, converts supported handwriting
to PDF, and publishes private derived files. A compatible AI assistant reads
them through its Google Drive integration using [custom review instructions](AI_INSTRUCTIONS.md).
The worker is independent of the AI provider.

```mermaid
flowchart TD
  A[iPad / Noteful] --> B[Google Drive native backups]
  B --> C[Linux worker: verify, decode, track revisions]
  C --> D[Private Drive folder: latest-two.png]
  C --> E[latest_note.pdf and recent.json]
  C --> F[notebook-index.json]
  D --> G[AI assistant: quick review]
  E --> H[AI assistant: full review]
  F --> H
```

## Features
- Mac-independent automated backup and read-only access to native notebooks.
- Drive change polling, periodic reconciliation, duplicate-name handling,
  verified downloads, incremental conversion and version retention.
- Latest edited page and previous distinct edited page (or adjacent context),
  side by side, as a high-resolution PNG with source revision information.
- Complete latest PDF and revision metadata with MD5 and SHA-256 checksums.
- Stable Drive file IDs, checksummed publication, warning-bearing partial
  conversions, and explicit unavailable notices when recovery is unsafe.
- A provider-neutral AI instruction template for efficient file retrieval,
  integrity verification, and feedback that supports independent learning.

## Requirements
Linux, Python 3.11+, rclone with Google Drive backend and backend copyid
support, a Google Drive account, Noteful native automatic backup to Drive,
and, for AI-assisted review, an assistant with custom or project instructions,
a Google Drive integration that can retrieve the published files, and visual
image/PDF access. Full-notebook integrity checks also require access to raw
PDF bytes and a checksum calculation tool. No AI API key is used by the worker.
Integration capabilities, availability and permissions vary by provider.
Check the licenses of all dependencies;
PyMuPDF is available under AGPL or commercial licensing.

## Setup
Use a dedicated Linux account and a private Drive folder. Never share notebook
artifacts publicly. The following is a manual setup for the experimental release.

1. In Noteful, enable automatic backup in native Noteful format to the Google
   Drive folder named `Noteful Backup`. Confirm a completed .noteful backup.
2. Create a separate private Drive folder named `Noteful Converted PDFs`.
   Do not put derived files in the source folder.
3. From the project directory:

```sh
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
mkdir -p bin config/noteful-drive
ln -s "$(command -v rclone)" bin/rclone
ln -s "$(command -v rclone)" config/noteful-drive/rclone
umask 077
cp config/settings.example.json config/settings.json
rclone --config config/noteful-drive/rclone.conf config
chmod 600 config/noteful-drive/rclone.conf
```

Configure a Google Drive remote named `bridge` in the interactive rclone
setup. Use an appropriate OAuth client and the minimum permissions that allow
reading native backups and writing the separate derived folder. The default
configuration expects the exact folder names above. Disable Drive changes
if your OAuth configuration does not support that endpoint.

```sh
rclone --config config/noteful-drive/rclone.conf lsd bridge:
.venv/bin/python worker.py run
```

Run the worker in the foreground first; after testing, use your own service
manager to keep it running. In a second terminal:
```sh
.venv/bin/python worker.py status
.venv/bin/python worker.py sync-now --wait 120
```

After a successful publication, get the four permanent file IDs:
```sh
rclone --config config/noteful-drive/rclone.conf lsjson \
  'bridge:Noteful Converted PDFs' --max-depth 1 --files-only
```

## Connect your AI assistant

1. Enable the assistant's Google Drive connector, plugin, extension or equivalent
   authorized file-access integration.
2. Fill in the four artifact IDs in [AI_INSTRUCTIONS.md](AI_INSTRUCTIONS.md)
   and paste the template into the assistant's custom, project or equivalent
   persistent instructions. Keep the filled-in version private.
3. Verify that the assistant can retrieve the actual PNG and PDF by ID or
   direct Drive link, inspect handwriting visually, and check revision metadata.
   Test a known new edit. This is a one-time setup, not a recurring folder search.

ChatGPT is one tested example; see [ChatGPT-specific setup](CHATGPT_INSTRUCTIONS.md).
Other assistants can use the same workflow if their integrations meet the
requirements above. A Drive integration that only returns indexed text or
snippets is not sufficient for reliable handwriting review. If an assistant
cannot retrieve raw PDF bytes or verify a checksum, it must disclose that
limitation rather than claim a verified full-notebook review. No compatibility
with every AI product is implied.

## Published files
| File | Purpose |
| --- | --- |
| latest-two.png | Fast check of recent handwriting |
| latest_note.pdf | Full latest notebook, exact verified PDF bytes |
| recent.json | Native revision, conversion status, selected pages, artifact IDs and checksums |
| notebook-index.json | Other notebooks and their PDF status and IDs |

Published artifacts may contain sensitive handwriting and metadata. Keep the
destination private. IDs are pinned locally after publication; retain the state
directory. A missing/replaced pinned file requires operator reconciliation.
Do not discard the pin or overwrite unknown files blindly.

## Limitations
Experimental package 1.21 decoder: validates the container index, page order,
active objects, layer and image references, supported pen colors, pressure data,
and pixel-eraser masks. Preserves embedded PDF pages and native paper PDFs.
Supports standard straight lines, filled end arrows, solid and dashed circle outlines, rounded
rectangles, closed polygon paths, cubic Bezier paths, unrotated JPEG elements
with rectangular cropping, flat imported PDF outlines and
blank pages. Other active shapes, unsupported line styles, additional annotation collections,
unknown ink flags, nonrectangular crops or unrecognized records trigger the
warning-bearing partial-conversion fallback where safe. No universal format coverage. Ink outlines, pressure widths, rounded corner geometry, and some style details
are approximations. Finite off-page pen strokes are clipped at the page boundary;
extreme coordinates are rejected. Observed flag-18 straightened ink mask patterns are handled using reference
PDF comparisons and one native-thumbnail comparison; unverified variants
are omitted with warnings in best-effort mode. Image cropping is visual clipping, not
redaction of the embedded source image. Page rendering is not guaranteed
pixel-identical to Noteful; compare against an official export before relying
on a new format. The worker never writes to native source files.

The TLV, container and ink parsing modules derive from the MIT-licensed
[noteful-mcp](https://github.com/openninoor/noteful-mcp) project; see
[third-party notice](noteful_reader/NOTICE) and [MIT license](noteful_reader/LICENSE).
The source is pinned to the commit in NOTICE; TLV type 0x14 handling is a
local extension. The strict validation and vector PDF adapter are separate.

The PNG uses observed revisions, not individual pen timestamps. First-seen
notebooks fall back to the last page; simultaneous page changes use descending
page order. A stale or unavailable latest conversion produces a notice rather
than old handwriting. A partial latest conversion displays recovered content
with a prominent warning, never an unqualified current status. Cloud upload delays, outages and non-atomic multi-file
publication still make freshness conditional. Verify actual PDF checksums
against current metadata and never grade a missing revision. Source failures
can leave previously published artifacts present; check worker status when
freshness is uncertain.

Originals and previous versions are retained locally, even after source
deletion. Monitor disk usage; configure private backup and retention policies.
No public network listener or webhook is required. Optional Nextcloud and
fallback rclone paths exist in the code but are disabled by default.
The fallback path can be set via NOTEFUL_FALLBACK_BRIDGE; enabling it requires
separately configured credentials and a manually verified identity pin.

## Tests
All included fixtures are synthetic. Run from the repository root:
```sh
for test in test_rebuild_backlog.py test_partial_conversion.py test_arrow.py test_reference_formats.py test_outline_bounds.py test_circles.py test_strict_decoder.py test_drive_pull.py test_adaptive.py test_watch.py test_failover.py test_latest_preview.py test_latest_pdf.py test_latency.py test_pipeline.py; do
  .venv/bin/python "$test" || exit 1
done
```
The pipeline test uses local rclone remotes and temporary directories.
Other tests mock the Drive operations and do not require cloud credentials.
A fresh live Drive installation still needs end-to-end validation.

## Benchmark
One observed interactive review improved from 31 seconds to 7 seconds
after introducing the fixed preview and exact connector retrieval instructions
in ChatGPT. This was a single-user measurement, not a controlled latency study or a
performance guarantee.

## Privacy and licensing
No personal notebooks, actual Drive IDs, credentials, account metadata,
service configuration, or logs are included. Do not commit local data,
filled-in custom instructions, state, or rclone configuration.
This project does not yet specify a project-wide license; vendored code retains its MIT license and dependency
licenses remain applicable. Review licensing before redistributing it.
Not affiliated with Noteful, Google, or OpenAI.

## Best-effort conversion and rebuild continuation

The worker and CLI first attempt strict conversion. If the native package,
document identity and active page order are valid but a feature cannot be
rendered, the fallback recovers independently validated page backgrounds,
ink and elements. Unknown record boundaries stop ink recovery on that
stream rather than guessing; unsupported objects are omitted with warnings.
Unknown layer visibility prevents rendering potentially hidden ink.
Unrecoverable package corruption or ambiguous page ordering still fails.
Every page of a partial PDF has a visible warning in a separate margin.
The latest PNG also has a visible warning, and recent.json and the index
carry status "partial" and page-specific warning details. Partial files
are not suitable for grading or claiming that handwriting is complete.
The previous PDF is retained in local version history when replaced.

The standalone CLI defaults to best effort; use --strict to reject any
unsupported content. The legacy Python convert() entry point remains
strict; best_effort() returns conversion status, warnings and stroke counts.
Budget-deferred conversions force another full worker cycle without
waiting for the periodic audit. Cached unsupported formats do not cause
a tight retry loop. The time limits remain in place.

The decoder was exercised on a private corpus of 75 notebooks with all
75 live PDFs verified after the backlog and residual-ink fixes. This is
not a claim of universal Noteful compatibility or exact visual equivalence.
Synthetic tests cover the partial fallback, metadata, corrupt-source
rejection, recovery and continuation scheduling.
