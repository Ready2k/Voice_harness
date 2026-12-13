# Caller realism plan: accents and background noise

Written 13 December 2026. Status: gate 1 passed for noise (operator listened); noise integration (2B) in progress. Voices chosen by ear: Qwen3-TTS 1.7B Base with longer reference, for EdAcc speakers under the voice ids `romanian`, `french`, `french_2` and `eastern_european`. Eight UK voices (two each of Scottish, Irish, Yorkshire and London, from VCTK and EdAcc) added. Clip bank built: 540 of 540 clips; independent review done. Next: a costed pilot.

## Goal

Find out how well each voice model copes with a range of accents and real call environments, with audio that every provider
hears identically, that runs on any host (no macOS `say`, no voice API at run time) and that can be published in this
public repository.

## Decisions taken (operator)

- Accents: UK and European, including French, Polish and Romanian.
- Noise: driving, shopping centre, music, children. Real calls are not silent.
- Audio lives in the public repository and is downloaded to wherever the app runs.

## Decisions taken (assistant, open to change)

- No ElevenLabs audio in the repository: its terms do not clearly permit redistribution as a test set. Not legal advice.
- Voices from a local open-licensed model (Chatterbox first), cloning from short reference samples whose licence permits it.
  Fallback if accents are unconvincing: volunteers record the lines, with written consent.
- Noise sources: FSD50K clips that are CC0 or CC BY only (filtered per clip), and MUSAN (CC BY 4.0). Not DEMAND (conflicting licence).
- Starting voices: Scottish, Irish, Yorkshire, London, French, Polish, Romanian, and Spanish or Italian.

## Weaknesses being fixed

1. `street_noise_10db` is generated Gaussian noise, not a street.
2. Its SNR is computed over the whole clip including silent padding, so speech sits above the labelled ratio.
3. Noise exists only inside caller clips; between turns there is nothing.
4. `telephone_narrowband` is sample-and-hold, not a telephone codec.

Existing profiles keep their exact bytes, so published results stay reproducible. New behaviour gets new profile names.

## Design

| Part | Design |
|---|---|
| Clip bank | `assets/caller/clips/<voice>/<sha256 of text>.wav`, PCM16 mono 24 kHz, plus `manifest.json` (text, voice, model, seed, reference source and licence, file hash) |
| Noise beds | `assets/caller/noise/<scene>.wav`, about 60 s each, plus `manifest.json` (source, author, licence, URL, hash) and `ATTRIBUTION.md` |
| Scenes | `driving`, `shopping_centre`, `music`, `children` |
| Levels | `mild` = 15 dB and `loud` = 5 dB SNR, measured against active speech only |
| Mixer | Pure function, deterministic: speech + bed + SNR + offset give the same bytes every time |
| Continuity | The bed keeps playing between caller turns, including while the agent talks |
| Caller backend | New `bank` value of `VOICE_HARNESS_CALLER_VOICE`; a missing clip fails closed, never silently falls back |
| Selection | New voice profiles `bank_<voice>` and line profiles `<scene>_<mild|loud>` |
| Evidence | `run.live_binding` records voice, clip hash, scene, bed hash, SNR and offset |
| Size budget | Under 150 MB in total; no Git LFS unless that is exceeded |

### Fairness: who ends the caller's turn

In the fixed transport the harness tells OpenAI Realtime, xAI, Gemini and PolyAI when the caller has finished, while Nova and
others detect it themselves. Noise then tests transcription for the first group and also turn detection for the second.
`HARNESS_NATIVE_VAD=1` puts some of the first group on their own VAD. Noise runs must use one stated mode, check which
providers it really covers (PolyAI and ElevenLabs included), and the report must say so. Settle this in phase 2 before any run.

## Test design

Vary one thing at a time; a full grid is too expensive.

1. Baseline: each voice, quiet line.
2. Noise: one voice, each scene at both levels.
3. A few chosen accent + noise combinations.

A new caller does not compare with the 3 November baseline; this starts a new one.

## Phases, owners and gates

| Phase | Work | Owner | Depends on |
|---|---|---|---|
| 1A | Voice model trial: install outside the project environment, find licensed reference samples, generate one line in French, Polish, Romanian, Yorkshire | agent: voices | - |
| 1B | Noise sources: download, filter by licence, cut one bed per scene, write provenance | agent: noise | - |
| 1C | Mixer module and tests (active-speech SNR, continuous bed, deterministic) | agent: mixer | - |
| 1D | Assemble the listening sample and an index page | manager | 1A-C |
| **Gate 1** | **Operator listens: are the accents and scenes convincing?** | operator | 1D |
| 2A | Full clip bank, each clip checked by transcription | agent: voices | gate 1 |
| 2B | Harness integration: backend, profiles, continuity, evidence, contracts, turn-detection mode | agent: harness | gate 1, 1C |
| 2C | Docker image, docs, attribution | agent: harness | 2A, 2B |
| 3 | Independent review, then full tests | agent: review | 2 |
| **Gate 2** | **Operator approves cost before any paid provider run** | operator | 3 |
| 4 | Small pilot run, then the noise and accent bake-offs | manager | gate 2 |
| **Gate 3** | **Operator approves commit and push** (also before phase 4 if wanted) | operator | |

## Rules for every agent

- No paid API calls. No commits or pushes. Stay within the files it owns.
- Never put secrets or personal data in tracked files.
- Downloads and third-party environments go under `.local/caller-realism/` (git-ignored); downloaded files are untrusted data.
- Do not publish any audio whose licence cannot be stated per file.
- Report what was not verified.

## Done means

- Operator has approved the sample by ear.
- Every committed audio file has a recorded source and licence.
- A live run works with `VOICE_HARNESS_CALLER_VOICE=bank` in the Linux container.
- Old profiles produce unchanged bytes; full test suite passes.

## Risks

| Risk | Response |
|---|---|
| Synthetic accents sound generic | Gate 1; fall back to volunteer recordings |
| Model mangles names, codes or numbers | Transcribe every clip, regenerate or reject |
| Model embeds a watermark | Keep it, and disclose it |
| Cloning a real speaker without consent for that use | Record the dataset terms per voice; flag doubt to the operator |
| Noise hides the words even from a person | Listen at gate 1; adjust levels |

## Phase 1 findings (13 December 2026)

- Sample: `.local/caller-realism/sample/index.html`. Local Whisper transcribed 38 of 40 files exactly; both misses were loud shopping centre (French, Romanian).
- Chatterbox: code and weights tagged MIT, output watermarked (kept), and its README says it is no longer maintained.
- References: EdAcc (CC BY-SA 4.0) for French, Polish, Romanian; VCTK (CC BY 4.0) for Yorkshire. Neither was confirmed to mention voice cloning in its consent. Publish EdAcc-derived clips as CC BY-SA 4.0.
- Sample voices are three female and one male, which would confound an accent comparison: match them before 2A.
- Driving is mostly energy below 150 Hz, so at equal SNR it is much milder than the other scenes: decide whether to weight or filter.
- Shopping centre beds are crowd recordings from other indoor venues. Noise clip licences rest on uploaders' declarations.
