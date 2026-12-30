# Automatic comedy Shorts and reviewed creator clips

The continuous worker checks `data/creator_clips/approved/*.json` before each matching `clip_short` or `clip_long` job. It picks the eligible record with the highest recorded `views` count. Missing counts default to zero. It skips used source hashes and duplicate topics. When the library has no unused records, Shorts can use automatic comedy sourcing. The normal generator remains available for both formats.

## Hands-free Shorts

On this installation the worker has `ENABLE_CLIP_FARM` enabled and the local file `data/creator_clips/automatic.enabled` is present. To enable the same feature in a fresh checkout, install the requirements and create that empty file. Rename it to pause new sourcing. Existing uploads and reviewed records are unaffected. The regular background worker and upload retry task handle these Shorts without another scheduler.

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
