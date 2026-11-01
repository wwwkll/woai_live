from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

RESOLUTION_PATTERN = r'^(original|1080p|720p|540p|custom:\d{2,5}x\d{2,5})$'


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Avatar(Strict):
    scene_id: str = Field(default='', max_length=64)
    name: str = Field(default='', max_length=30)
    persona: str = Field(default='', max_length=10000)
    voice: str = Field(default='', max_length=100)
    voice_mode: Literal['preset', 'design'] = 'preset'
    voice_params: dict = Field(default_factory=dict)
    voice_service_version: int = 1
    # 兼容旧数据保留；运行时由Service按已启用素材自动生成，不再由用户手动勾选。
    idle_pool: list[str] = Field(default_factory=list, max_length=1000)
    speaking_pool: list[str] = Field(default_factory=list, max_length=1000)
    initial_idle: str = Field(default='', max_length=64)
    render_resolution: str = Field(default='1080p', pattern=RESOLUTION_PATTERN, max_length=32)
    memory_rounds: int = Field(default=6, ge=0, le=20)
    overlay: bool = True


class AvatarCreate(Strict):
    """新建数字人只要求名称；人设、音色和素材池创建后再配置。"""
    name: str = Field(min_length=1, max_length=30)


class StartSession(Strict):
    """开播时冻结所选数字人；省略时使用当前默认数字人。"""
    avatar_id: str | None = Field(default=None, max_length=64)
    scene_id: str | None = Field(default=None, max_length=64)


class ResolutionSetting(Strict):
    resolution: str = Field(pattern=RESOLUTION_PATTERN, max_length=32)


class WhiteBalanceReview(Strict):
    version: int = Field(ge=1)
    mode: Literal['current', 'original']


class WhiteBalanceSettings(Strict):
    centers: list[tuple[float, float]] | None = Field(default=None, min_length=4, max_length=4)
    pose_id: str | None = Field(default=None, max_length=64)
    reference_checksum: str | None = Field(default=None, min_length=64, max_length=64)

    @field_validator('centers', mode='before')
    @classmethod
    def valid_regions(cls, value):
        from .color_matching import regions
        return list(regions(value)) if value is not None else None


class Service(Strict):
    provider: Literal['mock', 'deepseek', 'qwen3_tts', 'mimo_tts', 'musetalk']
    endpoint: str = Field(default='', max_length=500)
    model: str = Field(default='', max_length=200)
    api_key: str | None = Field(default=None, max_length=2000)
    clear_key: bool = False
    gfpgan: bool | None = Field(default=None, strict=True)
    render_fps: Literal[12, 25] | None = None


class IdleSelection(Strict):
    epoch: str
    asset_id: str
    start: str
    end: str
    duration: float
    selection_id: str | None = Field(default=None, max_length=64)
    choice: dict = Field(default_factory=dict)


class ScoreWeights(Strict):
    llm: float = Field(default=60, ge=0, le=100, allow_inf_nan=False)
    freshness: float = Field(default=25, ge=0, le=100, allow_inf_nan=False)
    duration: float = Field(default=15, ge=0, le=100, allow_inf_nan=False)

    @model_validator(mode='after')
    def positive_sum(self):
        if self.llm + self.freshness + self.duration <= 0:
            raise ValueError('每阶段评分权重不能全部为0')
        return self


class SelectionWeights(Strict):
    group: ScoreWeights = Field(default_factory=ScoreWeights)
    video: ScoreWeights = Field(default_factory=ScoreWeights)


class PlaybackSettings(Strict):
    """播放端时长贴合设置；当前只含语音结束后底片的加速上限。"""
    fit_speed_max: float = Field(default=1.3, ge=1.0, le=2.0)
    selection_weights: SelectionWeights = Field(default_factory=SelectionWeights)


class OriginalAudioFields(Strict):
    has_original_audio: bool | None = Field(default=None, strict=True)
    original_audio_types: list[Literal['person', 'environment', 'effect', 'other']] = Field(default_factory=list, max_length=4)
    original_audio_description: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def valid_original_audio(self):
        if len(set(self.original_audio_types)) != len(self.original_audio_types):
            raise ValueError('原声类型不能重复')
        if self.has_original_audio is True and (not self.original_audio_types or not self.original_audio_description):
            raise ValueError('有原声时必须填写类型和声音描述')
        if self.has_original_audio is False and self.original_audio_types:
            raise ValueError('无原声时不能指定声音类型')
        return self


class AssetEdit(OriginalAudioFields):
    chain_only: bool = Field(default=False, strict=True)
    scene_id: str | None = Field(default=None, max_length=64)
    name: str = Field(min_length=1, max_length=50)
    purpose: Literal['idle', 'idle_breath', 'interaction', 'transition'] = 'interaction'
    category: str = Field(default='普通说话', min_length=1, max_length=20)
    emotions: list[Literal['平静', '开心', '安慰', '疑问', '惊讶']] = Field(default_factory=lambda: ['平静'])
    description: str = Field(default='', max_length=500)
    start: str = ''
    end: str = ''
    confirmed: bool = False
    allow_speech: bool = True
    allow_self_loop: bool = False
    natural_loop_confirmed: bool = False
    trim_start: float = Field(default=0, ge=0)
    trim_end: float | None = Field(default=None, gt=0)
    loop_start: float = Field(default=0, ge=0)
    loop_end: float | None = Field(default=None, gt=0)
    safe_ends: list[float] = Field(default_factory=list, max_length=20)
    advanced_confirmed: bool = False
    speed_min: float = Field(default=0.9, ge=0.9, le=1.1)
    speed_max: float = Field(default=1.1, ge=0.9, le=1.1)
    manual_overrides: list[str] = Field(default_factory=list,max_length=20)


class OriginalAudioEdit(OriginalAudioFields):
    version: int = Field(ge=1)


class VoicePreview(Strict):
    text: str = Field(default='你好，很高兴认识你。',min_length=1,max_length=200)
    emotion: Literal['平静','开心','安慰','疑问'] = '平静'
    voice: str = Field(min_length=1,max_length=100)
    voice_params: dict | None = None


class VoiceRoll(Strict):
    """抽卡占位：随机生成设计音色参数；其余参数待需求确认。"""
    seed: int | None = Field(default=None, ge=0, le=2**31 - 1)
    emotion: Literal['平静','开心','安慰','疑问','惊讶'] | None = None
    parameters: dict = Field(default_factory=dict)


class VoiceDesignPreview(Strict):
    text: str = Field(default='你好，很高兴认识你。', min_length=1, max_length=200)
    params: dict = Field(default_factory=dict)


class Message(Strict):
    text: str = Field(min_length=1, max_length=500)


class TestPlan(Strict):
    avatar_id: str | None = Field(default=None, max_length=64)
    start: str
    end: str
    duration: float = Field(default=10, ge=1, le=60)
    seed: int = 1
    asset_id: str | None = None
    group_id: str | None = None
    category: str | None = '普通说话'
    emotion: str | None = None


class PlayerState(Strict):
    revision: Literal['stream-drain-2']
    pid: int = Field(ge=1)
    submitted_samples: int = Field(ge=0)
    base_samples: int = Field(ge=0)
    processed_us: int | None = Field(default=None, ge=0)
    available_pts: int | None = Field(default=None, ge=0)
    local_pts: int = Field(ge=0)
    buffering: bool
    stalled_ms: int = Field(ge=0)
    sink_state: int | None = None
    sink_error: int | None = None
    decoded_end: bool = False
    queued_frames: int = Field(default=0, ge=0, le=50)


class PlaybackAck(Strict):
    epoch: str
    task_id: str
    played_pts: int = Field(ge=0)
    clock_quality: Literal['device_reported', 'estimated', 'simulation']
    fault: str | None = Field(default=None, max_length=200)
    chunk_index: int | None = Field(default=None, ge=0, le=7)
    buffering: bool = False
    player_state: PlayerState | None = None


class PlaybackMetric(Strict):
    epoch: str
    task_id: str
    stage: Literal['playback.fetch', 'playback.boundary_wait', 'playback.decode_startup']
    chunk_index: int = Field(ge=0, le=7)
    duration_ms: float = Field(ge=0, le=600000, allow_inf_nan=False)
