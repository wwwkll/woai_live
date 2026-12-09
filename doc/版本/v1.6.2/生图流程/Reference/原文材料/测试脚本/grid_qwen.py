# -*- coding: utf-8 -*-
"""Qwen-Image 2.1 四宫格：同一场景同一目标，照博主工作流的节点与参数。

参数照博主：25 步、CFG 1、euler/simple、denoise 1；编码走 TextEncodeQwenImage21。
"""
import json
import os
import urllib.parse
import urllib.request

import make_plates as M
import gen_two_by_standard as G

OUT = r'C:\woai_live\_obey3'
os.makedirs(OUT, exist_ok=True)

PROMPT = (
    '生成一张严格两行两列、四个等大分镜的连续剧情图，格与格之间用干净的白色分隔线。'
    '以参考图1作为这间教室的唯一环境依据：老式中国高中教室、右侧整排白框窗与午后强光、'
    '最深处整面墨绿色黑板、四排旧木课桌、灰色水泥地；四格的环境、窗的位置、黑板与课桌排布必须前后一致。'
    '以参考图2作为那个男生的唯一长相与服装依据：乱蓬蓬的黑发、深蓝色校服衬衫、白领口与白袖口。'
    '以参考图3作为那位老师的唯一长相与服装依据：短寸头、黝黑粗粝的脸、黑色立领制服。'
    '四格里这两个人的脸和衣服必须完全一致。'
    '左上格：从教室后排看向前方的全景，四排学生全部趴在桌上睡觉，老师站在最里端黑板前，'
    '右手握一把宽厚的刀，左手提一个灰白的颅骨标本。'
    '右上格：同一机位，老师已经走下讲台，沿右侧靠窗的通道朝最后一排走来，右手垂着刀、左手提标本，'
    '学生仍然趴着。'
    '左下格：同一机位，老师停在最后一排那个男生桌边、俯下身看他，男生背对镜头坐着；'
    '男生旁边那张空桌上横放着一把刀。'
    '右下格：反打近景，那个男生抬起头看向老师，嘴微张，左脸颊上有一道红印，画面右缘是老师深色的肩背。'
    '四格的镜头景别与机位要有变化，但空间关系合理；不要出现额外的人；'
    '不要出现任何文字、标题、对白、字幕、水印。'
)


def wf(images, prompt, w, h, steps=25, cfg=1.0, prefix='grid/qwen21_4'):
    g = {
        "1": {"class_type": "UNETLoader",
              "inputs": {"unet_name": "qwen_image_2.1_int8_convrot.safetensors", "weight_dtype": "default"}},
        "2": {"class_type": "CLIPLoader",
              "inputs": {"clip_name": "qwen3vl_8b_int8_convrot.safetensors", "type": "qwen_image",
                         "device": "default"}},
        "3": {"class_type": "VAELoader", "inputs": {"vae_name": "qwen_image_2.1_vae_bf16.safetensors"}},
        "4": {"class_type": "TextEncodeQwenImage21",
              "inputs": {"clip": ["2", 0], "prompt": prompt, "negative_prompt": "",
                         "resolution": 1024, "vae": ["3", 0]}},
        "5": {"class_type": "QwenImage21Cache", "inputs": {"model": ["1", 0], "device": "auto", "dtype": "default"}},
        "6": {"class_type": "EmptyLatentImage", "inputs": {"width": w, "height": h, "batch_size": 1}},
        "7": {"class_type": "KSampler", "inputs": {"model": ["5", 0], "seed": M.SEED, "steps": steps,
                                                   "cfg": cfg, "sampler_name": "euler",
                                                   "scheduler": "simple",
                                                   "positive": ["4", 0], "negative": ["4", 1],
                                                   "latent_image": ["6", 0], "denoise": 1.0}},
        "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["3", 0]}},
        "9": {"class_type": "SaveImage", "inputs": {"images": ["8", 0], "filename_prefix": prefix}},
    }
    for i, name in enumerate(images, start=1):
        g[f'ref{i}'] = {"class_type": "LoadImage", "inputs": {"image": name}}
        g["4"]["inputs"][f"images.image_{i}"] = [f'ref{i}', 0]
    return g


def run(tag, refs, prompt, w, h, steps=25, cfg=1.0):
    imgs = list(refs)
    pid = G.submit(wf(imgs, prompt, w, h, steps, cfg))
    print(f'[{tag}] 提交 {pid} refs={len(imgs)} size={w}x{h} steps={steps} cfg={cfg}', flush=True)
    hist = G.wait(pid)
    outs = [v for node in hist.get('outputs', {}).values() for v in node.get('images', [])]
    if not outs:
        print(f'[{tag}] 失败', json.dumps(hist, ensure_ascii=False)[:800], flush=True)
        return None
    for im in outs:
        q = urllib.parse.urlencode({'filename': im['filename'], 'subfolder': im.get('subfolder', ''),
                                    'type': im.get('type', 'output')})
        with urllib.request.urlopen(f'{M.COMFY}/view?{q}', timeout=300) as r:
            blob = r.read()
        dst = os.path.join(OUT, f'{tag}.png')
        open(dst, 'wb').write(blob)
        print(f'[{tag}] -> {dst}', flush=True)
    with open(os.path.join(OUT, f'{tag}-prompt.txt'), 'w', encoding='utf-8') as f:
        f.write(prompt + f'\n\nsize={w}x{h} steps={steps} cfg={cfg} refs={imgs}\n')
    return dst


def main():
    env = M.upload_image(os.path.join(OUT, 's03-fix.png'))['name']
    mc = M.upload_image(os.path.join(OUT, 'face_mengchao.png'))['name']
    yd = M.upload_image(os.path.join(OUT, 'face_yandongxing.png'))['name']
    run('grid-qwen21-2x2-2048', [env, mc, yd], PROMPT, 2048, 1152)


if __name__ == '__main__':
    main()
