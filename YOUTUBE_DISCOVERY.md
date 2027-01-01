# Public comedy discovery

The original-recording worker reads public metadata for 16 channels and checks the free PeerTube and Internet Archive indexes. PeerTube searches include tagged comedy and keyword matches. Archive downloads and CC flags cannot qualify a clip by themselves.

## Read-only fallback

On Windows, open [Connect YouTube Reader.cmd](Connect%20YouTube%20Reader.cmd) from this folder. Complete Google's consent in the browser within 30 minutes. The helper verifies public channel access before saving the new connection. This is separate from renewing uploads.

Run `python -m scripts.connect_youtube_reader` on the machine running the worker. The browser asks for read-only YouTube access. Google calls that permission “View your YouTube account.” The reader only requests public metadata. It uses a separate local refresh token in the ignored data directory. Do not share that file or commit it. The uploader continues using its own credentials. An existing YouTube Data API key in `YOUTUBE_DATA_API_KEY` also works.

With a reader connection, the worker obtains channel uploads and checks public video statistics through the [YouTube Data API](https://developers.google.com/youtube/v3/docs/playlistItems/list). It also searches recent Creative Commons comedy and public-domain leads, including video references from archive records. Each candidate still needs a verified downloadable original, explicit free video and audio clearance and the checks in [CREATOR_CLIPS.md](CREATOR_CLIPS.md). Only the licensed master can be downloaded. YouTube view counts apply to the corresponding post only.

## Recovery and monitoring

The worker falls back to public Atom feeds for channels the API could not read. After HTTP 503 it waits 31 seconds and retries only failed feeds. In `data/creator_clips/original-scan.json`, `channels` contains current results and collection methods. `cached` preserves the last successful counts for an unavailable channel for up to seven days. Cached counts cannot trigger a release. Successful scans last six hours. Partial failures are retried at the next clip slot after twenty minutes. Adding a reader connection invalidates an older feed-only scan.

The upload task continues independently during a feed outage. A slot with no eligible recording closes without a placeholder. Offline checks run with `python -m unittest discover -s tests -p test_youtube_reader.py`.
