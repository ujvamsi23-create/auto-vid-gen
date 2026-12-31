# Original-sound comedy and reviewed creator clips

## Live clip worker

The local file `data/creator_clips/original.enabled` switches **both** clip slots to the free original-recording path. In this mode the worker skips the old clip generator, including approved commentary, stock, narration and music. The documentary and regular Short jobs are separate. A missing match leaves the clip slot empty. The worker continues its rotation.

The current installation has this marker. To activate it in a fresh checkout, install the requirements, keep `ENABLE_CLIP_FARM` enabled and create that empty file under the data directory. The marker, scan results and any evidence stay local. The first audio and text inspection loads the free Whisper base and RapidOCR models. No provider purchase or account sign-up is part of the workflow.

* At the next clip slot after six hours the worker refreshes public creator feeds, the PeerTube comedy index and Internet Archive discovery counts. A partial outage shortens that cache to twenty minutes. See `original-scan.json` for the last scan, counts, possible releases and unavailable feeds. A possible release still needs a successful source and media check.
* A candidate needs at least 100,000 views on a public post from the past 90 days. Internet Archive downloads and Commons page visits do not count as views. An eligible creator post must identify a single original master at Internet Archive, Wikimedia Commons or a supported PeerTube host. The linked item's owner and CC0 status must match. PeerTube releases can also qualify directly through a supported origin's local public video record and view count. The worker does not download YouTube streams.
* The initial filter recognizes a limited set of English first-person declarations covering the recording and original sound, [CC0](https://creativecommons.org/publicdomain/zero/1.0/) and absence of music. A royalty-free label, a music credit or permission to share an embed is insufficient. Metadata and creator statements can be inaccurate. This check cannot establish clearance of every possible third-party right. Material requiring public attribution links is excluded.
* The worker takes a complete standalone recording, preserves its framing, adds no speech or music, and copies AAC directly. Other audio codecs are transcoded to AAC. It checks for Full HD, an audible single audio track, recognizable speech, potential spoken or visible links and editorial issues. Text recognition uses sampled frames, with denser sampling at the end. Speech recognition and frame sampling can miss things.
* A Short can be up to 60 seconds in landscape or 180 seconds in portrait or square framing. Other eligible videos can run up to ten minutes. Source and output hashes, title, evidence and checks are saved together. YouTube publishing checks the output against its local release record, including on a queue retry. These clips do not go to Instagram.

The worker only publishes qualifying recordings and cannot promise a daily match. Permission to post does not guarantee monetization under [YouTube's reused content policy](https://support.google.com/youtube/answer/1311392?hl=en). Run `python -m unittest discover -s tests -p test_original_comedy.py` for offline regression tests.

## Earlier workflow when original mode is disabled

The continuous worker checks `data/creator_clips/approved/*.json` before each matching `clip_short` or `clip_long` job. It picks the eligible record with the highest recorded `views` count. Missing counts default to zero. It skips used source hashes and duplicate topics. When the library has no unused records, Shorts can use automatic comedy sourcing. The normal generator remains available for both formats.

### Narrated stock Shorts

The old stock marker `data/creator_clips/automatic.enabled` is disabled on this installation. This separate mode requires that file and an absent original-mode marker.

* Twice daily when a Short is requested, the worker refreshes eight public YouTube feeds and a [PeerTube search](https://sepiasearch.org/) for CC0 comedy. A post needs 100,000 views in the last 90 days to enter the trend pool. Scores favor recent posts. An upload date and current view count are used, so this measures popularity among recent posts. The worker retains the channel, ID and numbers privately in `signals.json`. It passes only broad themes and selected scene words to the writer.
* The worker tries licensed originals linked in popular posts first. It only follows matching [Mixkit](https://mixkit.co/license/) item pages. A bare CC0 label from another uploader is an unverified lead. If no linked master qualifies, the worker looks for related footage. The footage may be older and have no documented view count. Trend views always belong to the referenced post. Creator uploads, soundtracks and scripts are never copied.
* The provider must explicitly show a Free License and an official Full HD option. The worker limits requests to one selected stock master per 24 hours and skips restricted files. Review the [provider terms](https://mixkit.co/terms/) before changing that limit. It verifies silent MP4 metadata, dimensions, duration and file integrity. The license record, source date, SHA-256 and local file stay together under `data/creator_clips/`. The worker never writes to `approved/`.
* A short original monologue comes from a matching starter or the local model. The renderer uses a single voice, timed captions and a new mix. When picture runs short, it can finish with the spoken punchline in animated type. The same editorial, queue capacity, retry and account controls apply to all uploads. If a source fails, the regular clip rotation can continue. This is an opportunity to create a comedy Short each day, with no guaranteed number of releases.

The marker, footage, evidence and queue live outside Git. For a local regression test run `python -m unittest discover -s tests -p test_auto_comedy.py` without contacting outside services or publishing anything.

## Adding a cut

1. Place the original video directly under `data/creator_clips/`. Obtain a clean source with no embedded links, music credits or end cards in the chosen intervals. The renderer uses only its picture track. The media and clearance documents stay out of Git.
2. Check commercial reuse, editing, territories, and whether any public URLs are required. For owned footage or written permission, save the evidence file alongside the video. For public-domain or CC0 material, record the rights page. The software checks for evidence and a matching source hash. A reviewer must verify that the evidence covers the intended use. Popularity and a standard YouTube listing do not establish permission.
3. Copy the [worked example](examples/dinner.json) into a draft outside the approved folder. Set the source hash with `(Get-FileHash -Algorithm SHA256 -LiteralPath $file).Hash.ToLowerInvariant()`. Set `rights` to `public-domain`, `CC0`, `owned`, or `written-permission`. Use a local evidence filename for the last two. Use `views` only for a documented count. Keep permission text, credentials and contact information out of this JSON.
4. Write commentary specific to the footage. Supply 3–90 nonoverlapping chronological cuts in seconds, each lasting 1–10 seconds and spanning at most 15 minutes. Match total usable time to spoken duration. The edit can retime by up to 30 percent. Use `9:16` with at least 55 words or `16:9` with at least 200. The source must be Full HD or better. The optional `crop_width` controls the center crop.
5. Set `approved` and `commercial_edits_without_links` to true only after review. Moving the JSON into `approved` enables automatic public release when publishing is enabled. Use an isolated database and `--skip-upload` for local tests, since a production reservation also marks the topic as used.

The approved folder is trusted input. Do not automatically copy scraped manifests into it. The program does not download creator videos based on titles or URLs proposed by a language model.

## Publishing checks

Speech, dialogue, titles, overlays and chapter text pass the same link and production-note checks. Failed generated scripts are retried. Previously encoded material with suspect narration is withheld for review. The public description keeps editorial text, chapters, the synthetic media disclosure and hashtags. URLs and private source records remain local. Material requiring public license links needs a separate review.

The sample is the 1919 silent comedy [From Hand to Mouth](https://commons.wikimedia.org/wiki/File:From_Hand_to_Mouth_(1919).webm). The file page identifies it as public domain in the United States. The Short adds original commentary about how the editing creates a visual joke. Review [YouTube's reuse policy](https://support.google.com/youtube/answer/1311392?hl=en) before adding a new source.
