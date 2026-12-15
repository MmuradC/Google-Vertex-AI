# kaggle-mcp

Find a dataset on Kaggle and download it.

This is where the data is. GitHub has 5G *code*; Kaggle has 5G *datasets* —
network slicing, quality of service, coverage, cellular traces — which is what
"is there a 5G database out there" is usually reaching for.

## Tools

| Tool | Credentials | |
| --- | --- | --- |
| `search_datasets` | none | Search, with size, licence, downloads and usability per hit |
| `dataset_info` | none | One dataset in detail, including its licence |
| `dataset_files` | none | What is inside, with sizes, before you take it |
| `download_dataset` | **needed** | Download and unzip. **Writes to disk** |
| `list_downloads` | none | What has been downloaded so far |

## The split is the design

Kaggle's API divides cleanly, and this server is shaped around it — verified
against the live API rather than assumed:

- `/datasets/list`, `/datasets/view` and `/datasets/list/{ref}` all answer **200
  anonymously**. So searching, reading a licence and listing files work with
  nothing configured at all.
- `/datasets/download/{ref}` **404s anonymously**. Only that one needs
  `KAGGLE_USERNAME` and `KAGGLE_KEY`.

So you can browse the whole of Kaggle from a conversation on a fresh checkout,
and the first thing that asks you for anything is the download itself. In the
chat app those two variables are declared `${KAGGLE_USERNAME?}` — the `?` marks
them optional, so a missing key does not stop the server from starting.

## Credentials, when you want them

Kaggle → **Settings → API → Create New Token**. That downloads `kaggle.json`.
Either drop it at `~/.kaggle/kaggle.json`, or put the two values in `.env`:

```
KAGGLE_USERNAME=yourname
KAGGLE_KEY=...
```

Some datasets also need their terms accepted once, by hand, on the website. That
comes back as a 403 naming the dataset's URL rather than as a generic failure.

## What downloading is allowed to do

- **One destination.** `KAGGLE_DOWNLOAD_ROOT`, default `~/Downloads`. Paths are
  resolved and checked against it.
- **kaggle.com only.** `owner/slug` is normalised out of a ref or a dataset URL;
  anything else is refused.
- **A size ceiling.** Read from the metadata *before* the download starts and
  refused over `KAGGLE_MAX_MB` (500).
- **Zip entries are checked.** An archive naming `../` is refused rather than
  written — a zip is untrusted input, and this one arrives from a stranger.
- Annotated `destructive_hint`, so the chat asks first.

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `KAGGLE_DOWNLOAD_ROOT` | `~/Downloads` | The only directory downloads land in |
| `KAGGLE_MAX_MB` | `500` | Refuse datasets larger than this |
| `KAGGLE_TIMEOUT` | `600` | Seconds before a download is given up on |
| `KAGGLE_USERNAME` / `KAGGLE_KEY` | *(unset)* | Needed only to download |
