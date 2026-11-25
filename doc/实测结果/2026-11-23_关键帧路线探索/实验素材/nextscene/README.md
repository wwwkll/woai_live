---
pretty_name: Bud n Spud — Next-Scene Edit LoRA v1
pipeline_tag: image-to-image
tags:
- lora
- comfyui
- flux3
- budnspud
- clay-animation
---

# Bud n Spud — Next-Scene Edit LoRA v1

Generate an image-conditioned next scene using `budnspud-next-scene-edit-flux3_klein_v1.safetensors`. Four source→edited comparisons are below, including partial failures. This is not a guarantee of video-frame continuity.

**Workflow correction:** the creator-supplied edit JSON selects the chaos-scene adapter. The executed test explicitly selects the next-scene adapter named above. Both versions are archived.

## Scope and limitations

These are creator-supplied experimental adapters tested with the included ComfyUI graphs. Training configuration, exact training-data license and base-model redistribution terms have not been independently audited; this card does not grant a new license or assert commercial clearance. Existing weight files and training artifacts are left untouched. Generated examples are synthetic and are not temporal ground truth.

The lowercase prompt trigger is `budnspud`. The two recurring adult clay characters are described by appearance rather than assigning unconfirmed names: taller brown-haired man with blue shirt/red shorts; shorter round man with olive beanie, rainbow hoodie and olive trousers. Character count, actor assignment, hands and expressions still require visual review.

## Reproduction

Load a provided **API-format** graph with the referenced local model files installed. Submit using your own ComfyUI endpoint. Workflows contain no credentials or live endpoint. Exact prompts/seeds/settings are archived, not inferred from thumbnails. Sampling is Euler/simple, 50 steps, denoise1 and adapter strength1. Image generation uses the supplied square1MP setting (1024×1024); next-scene editing uses resize1MP and CFG1. Starting-scene CFG is3.5. Prompt upsampling/layout branches are bypassed in executed graphs by passing authored text directly to CLIPTextEncode; source graphs remain unchanged.

Model dependencies carried by the graphs: `flux3-image-klein-base-int8-convrot.safetensors`, `qwen3vl_4b_int8_convrot.safetensors` with CLIP type `flux3`, and `flux2-vae.safetensors`. These dependencies are not distributed here by this update.

## Four tested examples

### 01 popcorn

**start**

![ start ](examples/01_popcorn/start.png)

**next**

![ next ](examples/01_popcorn/next.png)

**Prompt:** budnspud, next scene. Both men recoil in open-mouthed comic surprise as popcorn bursts upward from the shared bowl. Retain both characters, clothing, couch, table, television and camera.

**Observed result:** Popcorn becomes airborne. Both identities, wardrobe and room broadly retained; source is already startled, so emotional escalation is limited.

[Executed workflow](workflows/executed/01_popcorn_next.json)

### 02 sandwich

**start**

![ start ](examples/02_sandwich/start.png)

**next**

![ next ](examples/02_sandwich/next.png)

**Prompt:** budnspud, next scene. The short man takes one huge bite from the towering sandwich while the tall man stares in exaggerated disbelief. Retain both characters, clothing, plate, couch, table and camera.

**Observed result:** Partial / actor failure: requested the short character taking a bite; output instead adds a sandwich-like stack near the tall character mouth. Do not treat as successful actor control.

[Executed workflow](workflows/executed/02_sandwich_next.json)

### 03 controller

**start**

![ start ](examples/03_controller/start.png)

**next**

![ next ](examples/03_controller/next.png)

**Prompt:** budnspud, next scene. The tall man raises both arms in triumphant laughter with his controller in one hand while the short man slumps in comic defeat holding his own controller on his lap. Retain identities, clothes, couch, table and camera.

**Observed result:** Partial: tall character raises arms, but controllers split/duplicate across his hands and the short character remains cheerful rather than slumped.

[Executed workflow](workflows/executed/03_controller_next.json)

### 04 pigeon

**start**

![ start ](examples/04_pigeon/start.png)

**next**

![ next ](examples/04_pigeon/next.png)

**Prompt:** budnspud, next scene. The two men bow theatrically toward the crowned pigeon on the table, with one hand each laid over their chest. Keep the tiny crowned pigeon upright, both identities, clothes, room and camera unchanged.

**Observed result:** Partial: both add hand-to-chest gestures; bowing is mild and the short character closes his eyes. Crowned pigeon and room retained.

[Executed workflow](workflows/executed/04_pigeon_next.json)

## Separate two-reference OmniRef experiment

The popcorn starting/edit pair was uploaded as `<Picture 1>` and `<Picture 2>` to `MiniMaxH3ReferenceToVideo`, using `fasth3_omniref_8step_pruned_int8_convrot.safetensors` (Euler,8steps, supplied sigma shifts12/3,1MP,24fps). This is a **separate video model**: the image LoRA was used to create its reference stills, not applied to the video checkpoint.

A requested5s snaps to124 frames; saved video is approximately5.167s at1376×768 with an audio stream. Full decoding passed. Sampled opening/middle/end frames preserve two characters, clothes and room, show airborne popcorn in the middle and scattered popcorn at the end. Hand detail is less coherent during the burst; this is not proof of perfect temporal anatomy or causality. Native audio is present but semantic audio quality was not reviewed.

Despite the supplied filename containing `FirstAndLast`, these are **reference-image slots**, not first/last-frame constraints. The output is not guaranteed to reproduce either reference exactly. This is one controlled example, not generalization evidence.

[Download the native video](examples/omni-reference-test/05_omni_popcorn.mp4)

![Opening](examples/omni-reference-test/omni_opening.jpg)
![Burst](examples/omni-reference-test/omni_middle.jpg)
![Result](examples/omni-reference-test/omni_result.jpg)
