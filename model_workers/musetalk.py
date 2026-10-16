"""MuseTalk 1.5 动态源帧内核；无正反循环、无不可信pickle。"""
from collections import OrderedDict
from pathlib import Path
import threading
import tempfile

UPSTREAM = '0a89dec45a0192b824e3cf4daf96c239440c5ed8'


class FrameProvider:
    """所有特征共享(asset_version,source_frame_index)键；缓存按字节有界。"""
    def __init__(self,loader,prepare,memory_limit=1024**3):
        self.loader,self.prepare=loader,prepare
        self.limit=memory_limit
        self.cache=OrderedDict()
        self.bytes=0

    def get(self,asset_version,index):
        key=(asset_version,index)
        if key in self.cache:
            self.cache.move_to_end(key)
            return self.cache[key][0]
        frame=self.loader(asset_version,index)
        values=self.prepare(frame)
        size=sum(getattr(v,'nbytes',0) for v in values.values())
        for v in values.values():
            if hasattr(v,'getbands') and hasattr(v,'size'):
                size+=v.width*v.height*len(v.getbands())
        latent=values.get('latent')
        if hasattr(latent,'nelement'):size+=latent.nelement()*latent.element_size()
        if size>self.limit:raise ValueError('单帧特征超出内存预算')
        while self.cache and self.bytes+size>self.limit:
            _,(_,old)=self.cache.popitem(last=False);self.bytes-=old
        self.cache[key]=(values,size);self.bytes+=size
        return values


class MuseTalkBackend:
    interface_version='1.0'

    def __init__(self,model_root,device='cuda:0',batch_size=4):
        import torch
        from transformers import WhisperModel
        from musetalk.utils.audio_processor import AudioProcessor
        from musetalk.utils.face_parsing import FaceParsing
        from musetalk.utils.utils import load_all_model
        self.torch=torch
        self.device=torch.device(device)
        root=Path(model_root).resolve()
        for file in ('musetalkV15/unet.pth','musetalkV15/musetalk.json','whisper/config.json'):
            if not (root/file).is_file():raise ValueError('MuseTalk模型文件缺失：'+file)
        self.vae,self.unet,self.pe=load_all_model(unet_model_path=str(root/'musetalkV15/unet.pth'),
                                                unet_config=str(root/'musetalkV15/musetalk.json'),
                                                vae_type='sd-vae',device=self.device)
        self.pe=self.pe.half().to(self.device)
        self.vae.vae=self.vae.vae.half().to(self.device)
        self.unet.model=self.unet.model.half().to(self.device)
        self.audio=AudioProcessor(feature_extractor_path=str(root/'whisper'))
        self.whisper=WhisperModel.from_pretrained(str(root/'whisper'),local_files_only=True).to(device=self.device,dtype=self.unet.model.dtype).eval()
        self.whisper.requires_grad_(False)
        self.parser=FaceParsing(left_cheek_width=90,right_cheek_width=90)
        self.batch_size=batch_size
        self.lock=threading.Lock()

    def capabilities(self):
        return {'interface_version':'1.0','provider':'musetalk','upstream':UPSTREAM,'model':'1.5',
                'dynamic_frame_input':True,'simulation':False,'streaming':'sentence_input/frame_output'}

    def prepare_frame(self,frame):
        import cv2
        import numpy as np
        from musetalk.utils.preprocessing import get_landmark_and_bbox
        from musetalk.utils.blending import get_image_prepare_material
        # 固定上游函数要求图像路径；只在素材准备阶段使用临时PNG。
        with tempfile.TemporaryDirectory(prefix='woai-preprocess-') as directory:
            input_path=str(Path(directory)/'frame.png')
            if not cv2.imwrite(input_path,frame):raise ValueError('准备帧写入失败')
            try:boxes,frames=get_landmark_and_bbox([input_path],0)
            except Exception as exc:raise ValueError('人脸检测失败，此帧不适用说话') from exc
        box=list(boxes[0])
        if not any(box):raise ValueError('此源帧未检测到人脸，不能用于说话')
        x1,y1,x2,y2=box
        y2=min(y2+10,frame.shape[0]);box=[x1,y1,x2,y2]
        if x2<=x1 or y2<=y1:raise ValueError('无效人脸区域')
        crop=cv2.resize(frame[y1:y2,x1:x2],(256,256),interpolation=cv2.INTER_LANCZOS4)
        with self.torch.no_grad():latent=self.vae.get_latents_for_unet(crop).cpu()
        mask,crop_box=get_image_prepare_material(frame,box,fp=self.parser,mode='jaw')
        return {'frame':frame,'box':np.asarray(box),'latent':latent,'mask':mask,'crop_box':np.asarray(crop_box)}

    def generate(self,audio_path,frame_refs,provider,cancelled=lambda:False):
        import cv2
        import numpy as np
        from musetalk.utils.blending import get_image_blending
        torch=self.torch
        with self.lock,torch.no_grad():
            features,length=self.audio.get_audio_feature(str(audio_path),weight_dtype=self.unet.model.dtype)
            chunks=self.audio.get_whisper_chunk(features,self.device,self.unet.model.dtype,self.whisper,length,
                                                 fps=25,audio_padding_length_left=2,audio_padding_length_right=2)
            if len(frame_refs)<len(chunks):raise ValueError('计划帧数不足以覆盖实际音频')
            for begin in range(0,len(chunks),self.batch_size):
                if cancelled():raise InterruptedError('口型取消，拒收后续帧')
                refs=frame_refs[begin:begin+self.batch_size]
                refs=refs[:len(chunks)-begin]
                prepared=[provider.get(ref['asset_version'],ref['source_frame_index']) for ref in refs]
                audio=torch.stack(chunks[begin:begin+len(refs)]).to(self.device)
                latent=torch.cat([p['latent'] for p in prepared],dim=0).to(device=self.device,dtype=self.unet.model.dtype)
                prediction=self.unet.model(latent,torch.tensor([0],device=self.device),encoder_hidden_states=self.pe(audio)).sample
                reconstructed=self.vae.decode_latents(prediction.to(dtype=self.vae.vae.dtype))
                for index,(ref,p,mouth) in enumerate(zip(refs,prepared,reconstructed)):
                    if cancelled():raise InterruptedError('口型取消')
                    x1,y1,x2,y2=p['box'].tolist()
                    mouth=cv2.resize(mouth.astype(np.uint8),(x2-x1,y2-y1))
                    frame=get_image_blending(p['frame'].copy(),mouth,p['box'].tolist(),p['mask'],p['crop_box'].tolist())
                    yield {'pts':(begin+index)*1920,'source':ref,'frame':frame}
