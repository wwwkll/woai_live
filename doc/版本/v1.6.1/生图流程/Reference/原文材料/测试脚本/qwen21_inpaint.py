# -*- coding: utf-8 -*-
"""Qwen 2.1 Turbo 遮罩局部重绘：只改遮罩内，遮罩外保持原像素。

照搬工作流 Qwen2.1-turbo-9步-局部重绘 组的节点关系，
去掉本机没有的「一致性无偏移」LoRA（缺失时不影响遮罩隔离）。
"""
import json
import os
import subprocess
import sys
import time
import urllib.error
import uuid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qwen21_edit as Q  # noqa: E402

TEMP = os.environ['TEMP']
OUT = os.path.join(TEMP, 'qwen21_inpaint')
FFMPEG = r'D:\ComfyUI-aki-v1.5\ffmpeg-7.0.2-essentials_build\bin\ffmpeg.exe'


def make_mask(src, dst, x, y, w, h):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    probe = subprocess.run([FFMPEG.replace('ffmpeg.exe', 'ffprobe.exe'), '-v', 'error',
                            '-select_streams', 'v:0', '-show_entries', 'stream=width,height',
                            '-of', 'csv=p=0:s=x', src], capture_output=True, text=True)
    size = probe.stdout.strip() or '1008x560'
    subprocess.run([FFMPEG, '-y', '-v', 'error', '-f', 'lavfi',
                    '-i', 'color=c=black:s=%s' % size,
                    '-vf', 'drawbox=x=%d:y=%d:w=%d:h=%d:color=white:t=fill' % (x, y, w, h),
                    '-frames:v', '1', dst], check=True)
    return dst


def build(image_name, mask_name, prompt, prefix, seed=None):
    seed = seed or uuid.uuid4().int % (2 ** 50)
    return {
        '1': {'class_type': 'UNETLoader', 'inputs': {
            'unet_name': 'qwen_image_2.1_turbo_int8_convrot.safetensors', 'weight_dtype': 'default'}},
        '2': {'class_type': 'CLIPLoader', 'inputs': {
            'clip_name': 'qwen3vl_8b_int8_convrot.safetensors', 'type': 'qwen_image', 'device': 'default'}},
        '3': {'class_type': 'VAELoader', 'inputs': {'vae_name': 'qwen_image_2.1_vae_bf16.safetensors'}},
        '4': {'class_type': 'RandomNoise', 'inputs': {'noise_seed': seed}},
        '5': {'class_type': 'KSamplerSelect', 'inputs': {'sampler_name': 'euler'}},
        '6': {'class_type': 'ManualSigmas', 'inputs': {'sigmas': Q.SIGMAS}},
        '7': {'class_type': 'LoadImage', 'inputs': {'image': image_name}},
        '8': {'class_type': 'LoadImage', 'inputs': {'image': mask_name}},
        '9': {'class_type': 'ImageToMask', 'inputs': {'image': ['8', 0], 'channel': 'red'}},
        '10': {'class_type': 'GH_MaskCropV2', 'inputs': {
            '图像': ['7', 0], '遮罩': ['9', 0], '遮罩填充': False,
            '扩展系数上': 1.6, '扩展系数下': 1.6, '扩展系数左': 1.6, '扩展系数右': 1.6,
            '输出尺寸': '原像素', '自定义宽': 1024, '自定义高': 1024, '倍数取整': 8}},
        '11': {'class_type': '图像缩放V2_孤海', 'inputs': {
            '图像': ['10', 1], '遮罩': ['10', 2], '宽度': 512, '高度': 512,
            '缩放方法': '按长边等比例', '将边缩放到': 1536, '缩放插值': 'Lanczos',
            '缩放模式': '拉伸', '固定方向': '居中', '执行条件': '总是',
            '填充颜色': '#364254', '整除数': 8}},
        '12': {'class_type': 'TextEncodeQwenImage21GH', 'inputs': {
            'clip': ['2', 0], 'vae': ['3', 0], 'mask': ['11', 3], 'image_01': ['11', 0],
            'prompt': prompt, 'negative_prompt': '',
            'latent_width': ['11', 1], 'latent_height': ['11', 2],
            'mode': '填充', 'ref_image_size': '自动'}},
        '13': {'class_type': 'LoraLoaderModelOnly', 'inputs': {
            'model': ['1', 0], 'lora_name': 'Qwen2.1 一致性无偏移_GH_V1.0.safetensors',
            'strength_model': 0.48}},
        '14': {'class_type': 'BasicGuider', 'inputs': {'model': ['13', 0], 'conditioning': ['12', 0]}},
        '15': {'class_type': 'SamplerCustomAdvanced', 'inputs': {
            'noise': ['4', 0], 'guider': ['14', 0], 'sampler': ['5', 0],
            'sigmas': ['6', 0], 'latent_image': ['12', 2]}},
        '16': {'class_type': 'VAEDecode', 'inputs': {'samples': ['15', 0], 'vae': ['3', 0]}},
        '17': {'class_type': 'GH_CropRestore', 'inputs': {
            '接缝': ['10', 0], '裁剪图像': ['16', 0], '裁剪遮罩': ['11', 3],
            '背景图像': ['7', 0], '遮罩扩展百分比': 5, '遮罩羽化百分比': 5}},
        '18': {'class_type': 'SaveImage', 'inputs': {'images': ['17', 0], 'filename_prefix': prefix}},
    }


def main():
    src = r'C:\Users\j\AppData\Local\Temp\dsh-nAj4Ki\s10s11_out\grid_p2.png'
    mask = make_mask(src, os.path.join(OUT, 'teacher_mask.png'), 600, 0, 240, 560)
    print('遮罩已生成：' + mask, flush=True)
    image_name = Q.upload(src)
    mask_name = Q.upload(mask)
    print('图/遮罩已上传：%s / %s' % (image_name, mask_name), flush=True)
    prompt = '把人物改为弯腰姿势，右手掌心向下按在前方课桌桌面上，上身俯下看向桌面；画面其余部分保持原样。'
    graph = build(image_name, mask_name, prompt, 'qwen21-inpaint/t1')
    pid = Q.submit(graph, 'inpaint_01')
    if not pid:
        return
    outputs = Q.wait(pid, 'inpaint_01')
    if outputs:
        Q.download(outputs, 'inpaint_01')


if __name__ == '__main__':
    main()
