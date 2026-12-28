# Film2Doc field tests

[Home](README.en.md) · [简体中文](TESTED.md) · [Guide](START.en.md)

These runs used the project author's accounts and environments through 28 December 2026. One complete 10½-minute short has been processed under the current rules, version 31. The features and full season used older versions. The samples and review methods differ across rows, so the results cannot rank models.

## Seven examples from 39 documents

We parsed 38 earlier documents and the [Sprite Fright record](film2doc/sprite-fright.md) for a total of 77,342 entries. Shots, visuals, dialogue and sound are counted separately, even when they describe the same event. Each episode or reel has its own document. Timecodes refer to the editions we used. Some details below contain spoilers.

### Searching · What does a photo establish?

At 00:29:15.483 we see a signature and photo. A young man appears at the door at 01:00:51.345. Could we name him yet? An incoming call at 01:27:46.125 provides an image to compare with the photo. A connection to a contact at 00:04:43 remains tentative even after reviewing the relevant frames. 105 segments, 7,293 entries.

### BoJack Horseman · Back at the observatory

Compare the promise in episode 8 at 07:08–07:38 with the solitary return in episode 12 at 23:56–24:36. Both scenes were logged, but the link emerged during a season review. Intentionality is an interpretation. The count covers season 1 episodes 5–12, with 9,604 entries. Across the last three episodes, 34 of 36 sampled visuals and 17 of 22 sampled sounds matched.

### The Up series · Same words, different edits

At seven, a child holds a rope as the maxim plays. At 28, the second reel shows two families at 01:12:50.727–01:12:54.727. The rope returns at 01:12:57.927. Separate speech and visual entries reveal the three-second gap. The count includes four documents for ages 14, 21 and both reels at 28, totalling 9,775 entries. The first film is a comparison only.

### Black Mirror · When does a replay become clear?

In season 1 episode 3 a line is heard at 43:43. Only at 44:02.440 does a rewind make the replay clear. A correction that identified it too soon was withdrawn. The reveal was logged separately. Full search and revision notes can spoil this moment. 2,295 entries.

### Everything Everywhere All at Once · Language and frame shape

146 segments, 6,611 entries. The record locates all three sampled switches between Mandarin, Cantonese and English. It misses aspect ratio changes across worlds. To study composition, check the frames on both sides of the transition. Reviewers did not listen to every line again.

### Oppenheimer · A number and a voice

Three hours, 191 segments, 13,161 entries. The calls at 90, 60 and 30 seconds and from 17 down to 1 made 20 entries. All had unknown speakers, yet a search for uncertainty missed them. The revision added searchable flags and reasons, preserving numbers, possible speakers and notes. This pass reviewed the records alone.

### Tenet · A missing cut

162 segments, 6,891 entries. Ten visual details, three causal links and one bookend reference matched the checks. Two of nine audio checks were off. A separate check found 28 cuts missing from both the candidate list and the record. Exact shot counts still need a frame review.

## Sprite Fright · A second search finds a shot the AI missed

We gave a new AI conversation only the final record and asked what happened to the portable stereo the boy carried on his shoulder. The AI traced it being pushed over the edge at 06:46.875, hitting the water at 06:48 and going dark at 06:50. It concluded that the film never mentioned it again.

In the [local player](guide/index.html), “音响” (stereo) returns no matches across the four tracks. The record calls it “录音机” (recorder). That search returns 14 entries, including [a shot starting at 09:27.375](guide/index.html#record=w0009-sh-0013) that shows a mossy recorder in the credits.

| 00:39.800 · The boy with the recorder | 06:47.500 · Over the edge | 09:28.500 · End credits |
| --- | --- | --- |
| ![A boy carrying a recorder](assets/carry.jpg) | ![Sprites pushing the recorder over the edge](assets/fall.jpg) | ![A recorder covered in moss](assets/credits.jpg) |

The times in the table mark the exact frames shown. The AI missed a clue in the credits. The images alone cannot establish whether this is the same recorder that fell into the water. The source package includes the full record. The demo ZIP also includes the unedited film.

| Task | Time | Usage in this run |
| --- | --- | --- |
| Watch the short and build the record in Codex | About 40 minutes | About two percentage points of the account's weekly allowance |
| Answer three questions from the text in a new conversation | 62 seconds | About USD 0.07 according to the command-line estimate |

The tasks used different billing methods. Time and cost vary with the model, media and depth of review.

## Starting from a ZIP

- Two independent Codex sessions followed the Chinese and English guides respectively. Each produced a final document for a 23-second clip. In one run, adjacent clips shared a few moments of audio. A single shout may therefore have been logged twice. Check the overlap before counting sound events.
- In an earlier installation check on Debian 13.7 with Python 3.12.14 and FFmpeg 7.1.5, Codex processed images and audio directly without Whisper, made a fresh record for Night Crossing and used the player to locate moments in the video. The new document contained 17 records and the bundled storyboard had 18. The tester had seen the example, so this checks the workflow only. The counts do not measure accuracy.

## Completed runs

| Who watches, who listens | Finished | Rules used | Result |
|---|---|---|---|
| Claude watches, Codex listens | 27 series episodes, 6 shorts and single episodes of 17 to 51 minutes, 3 features of 100 to 150 minutes | Versions 9 to 30 | All finished and sealed. Spot checks on the last three episodes of one animated season: picture 34 of 36 right, sound 17 of 22 right |
| Codex watches and listens itself, following the steps here | 1 animated short of ten and a half minutes, watched in 40 minutes | Version 31 | Finished and sealed, with local writes confined to the work folder. The model still ran online. A separate AI review led to 12 revisions: of 104 lines of dialogue, 3 were misheard and 2 were missed; 1 item in the picture was left out. For sound effects and music, only a few times were checked. The steps for sending pictures were changed afterwards, and the updated steps were tried on short clips with one and two windows |
| Codex watches and listens itself, with earlier steps | 3 documentaries of 52, 100 and 135 minutes | Versions 20 to 30 | All finished and sealed. They did not use default permissions |
| Codex watches, a second Codex listens | 2 features, 103 minutes and 3 hours, on Linux | Version 22 for the 3-hour one, version 30 for the 103-minute one | Both finished and sealed. Default permissions block this, so it is not the recommended way |
| Gemini in Antigravity handles video and audio | One documentary episode (39 min 20 sec), one animated episode (25 min 46 sec) and two 5-minute clips | Early workflow for the documentary, version 16 for the animation | Both episodes were processed in full and sealed. We checked 16 moments in the animated episode: 7 right, 8 with small problems, 1 where two lines were given to the wrong person. The notes rarely flagged uncertainty in that episode |
| Claude watches, Gemini listens | 5-minute clips only, 3 times | Version 8 for the latest | All finished and sealed. Sound went through the Gemini API, and that program is not included here |

## Open questions

Both full-episode runs with Gemini predate version 31. We had not repeated them with version 31 at the time of this review. We have yet to verify the experience with a fresh account, the capacity of a free Antigravity account or combinations beyond this table.
