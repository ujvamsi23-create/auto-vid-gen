# Documentary covers

The production SQLite history acts as the queue. Each saved 16:9 documentary or long commentary is eligible for artwork during rendering and while queued. The release task checks for staged artwork even when the video queue is empty. It keeps generating covers during a permission hold, then retries the thumbnail separately. Shorts, failed jobs and local-only videos cannot have artwork published. The five original video IDs and artwork are recorded in [the design prompts](data/thumbnails/prompts.md).

## Design

Use the built-in image generator. Give each film its own editorial composition following the examples in the prompts file. Use the topic, chapter titles and summary as data only. Choose one specific, accurate, instantly recognizable subject or an obvious visual metaphor. Verify numerical claims before using them. Avoid fabricated quotes, invented events, misleading imagery, gore and sensationalized victims. When the facts are uncertain, use a descriptive headline.

Request one full-bleed landscape 16:9 thumbnail. Give the right half to the subject, with strong directional lighting, clear separation and one or two vivid colors against deep shadow. Put a two- to four-word uppercase headline in two tightly spaced lines on the left. Use an extra-bold condensed face, warm white above golden yellow, and quiet negative space behind the text. Leave at least six percent margin around the letters. Keep the lower right clear for the duration. Omit all other writing, logos, interface elements and borders. Inspect the image at small size and check spelling, visual accuracy and legibility before staging it. Regenerate if these checks fail.

## Workflow

A local Codex automation called **Create documentary thumbnails** checks the queue every 30 minutes while the device and Codex are available. It uses the same built-in image generator as the first five redesigns. Video generation can proceed while the artwork is being prepared. Images may appear after the video goes live.

1. Run `python -m scripts.thumbnails pending` in this checkout. A null video ID means that the script was saved but there is no published video yet.
2. For a job without artwork, save its reviewed PNG and prompt in `data/thumbnails/artwork` as `RUN_ID.png` and `RUN_ID.txt`. Run `python -m scripts.thumbnails stage RUN_ID PNG_PATH` to export a 1280 × 720 JPEG in `ready`. The first five covers are named by YouTube ID.
3. The main pipeline checks for staged artwork after recording a successful long-form publication. The scheduled pass also runs `python -m scripts.thumbnails flush`. Both paths require a saved original before calling YouTube. Errors stay separate from video receipts. A missing full-resolution original can simply mean YouTube is still processing the video.
4. Run `python -m scripts.thumbnails verify VIDEO_ID` to compare the public thumbnail with the new JPEG after YouTube refreshes its cache. A mismatch can be checked again without uploading.

The `originals` directory retains the previous public thumbnail for each video. The `receipts` directory records accepted changes. Pulse links to both versions from the Video pipeline tab. All of these files are local and excluded from Git.

If YouTube refuses custom thumbnail access, automatic attempts pause for 12 hours. Check the channel's [feature eligibility](https://support.google.com/youtube/answer/9722880) in YouTube Studio and complete phone verification if requested. Once access has been confirmed, `python -m scripts.thumbnails apply VIDEO_ID` retries one approved image immediately. It does not create another video. After a successful retry, flush can handle the rest.

## Sources for numeric headlines

The flight timeline for the 151-second headline is in the [ESA investigation of flight VV22](https://www.esa.int/Newsroom/Press_Releases/Loss_of_flight_VV22_Independent_Enquiry_Commission_announces_conclusions). The 35-day figure refers to the [December 2018 to January 2019 partial US shutdown](https://www.cbo.gov/publication/54937).
