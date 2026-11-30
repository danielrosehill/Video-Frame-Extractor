# Demo clips

These two 15-second clips ship with the app as demo material ("Open demo clip") and are used for the README screenshots. Both were trimmed and re-encoded on 2026-11-30 from Wikimedia Commons originals. The licences were verified through the Commons API on the same date. The clips are not covered by the app's licence.

| File | Content | Source | Licence | Credit |
| --- | --- | --- | --- | --- |
| `tampere-underpass-16x9.mp4` | Walk through a pedestrian underpass at Tampere railway station, with signage, departure board and lift. 1920x1080, 25 fps CFR, 375 frames, no audio, 6.5 MB. Source 13–28 s. | [File:A Walk Through the Rongankatu Underpass, Tampere.webm](https://commons.wikimedia.org/wiki/File:A_Walk_Through_the_Rongankatu_Underpass,_Tampere.webm) (via soundsofchanges.eu, recorded 2018-02-14) | [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/) | "A Walk Through the Rongankatu Underpass, Tampere" by Laura Vaara, soundsofchanges.eu, CC BY 3.0. Trimmed and re-encoded. |
| `munich-cellar-portrait.mp4` | Handheld portrait walk through the cellar of an apartment block in Munich, with electrical panels, pipes and corridors. 1080x1920, 25 fps CFR, 375 frames, no audio, 7.7 MB. Source 68–83 s. | [File:Walk through a seemingly endless cellar below an appartment block in Munich, Germany.webm](https://commons.wikimedia.org/wiki/File:Walk_through_a_seemingly_endless_cellar_below_an_appartment_block_in_Munich,_Germany.webm) (Pittigrilli, 2023-11-08) | [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/) | None required. Credit: Pittigrilli. |

## How they were made

```sh
ffmpeg -ss 13 -i tampere.webm -t 15 -an -c:v libx264 -preset slow -crf 23 -pix_fmt yuv420p -r 25 -movflags +faststart tampere-underpass-16x9.mp4
ffmpeg -ss 68 -i munich.webm  -t 15 -an -c:v libx264 -preset slow -crf 23 -pix_fmt yuv420p -r 25 -movflags +faststart munich-cellar-portrait.mp4
```

The source files are VP9 1080p 57 s (Tampere) and VP8 1080x1920 237 s (Munich), both 25 fps. The audio is dropped because the app doesn't use it.
