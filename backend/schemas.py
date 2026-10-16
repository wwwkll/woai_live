from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class Avatar(Strict):
    name: str = Field(default='', max_length=30)
    persona: str = Field(default='', max_length=10000)
    voice: str = Field(default='', max_length=100)
    voice_service_version: int = 1
    idle_pool: list[str] = Field(default_factory=list, max_length=100)
    speaking_pool: list[str] = Field(default_factory=list, max_length=100)
    memory_rounds: int = Field(default=6, ge=0, le=20)
    overlay: bool = True


class Service(Strict):
    provider: Literal['mock', 'deepseek', 'qwen3_tts', 'musetalk']
    endpoint: str = Field(default='', max_length=500)
    model: str = Field(default='', max_length=200)
    api_key: str | None = Field(default=None, max_length=2000)
    clear_key: bool = False


class AssetEdit(Strict):
    name: str = Field(min_length=1, max_length=50)
    purpose: Literal['idle', 'interaction', 'transition'] = 'interaction'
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
    speed_min: float = Field(default=0.9, ge=0.9, le=1.1)
    speed_max: float = Field(default=1.1, ge=0.9, le=1.1)
    manual_overrides: list[str] = Field(default_factory=list,max_length=20)


class VoicePreview(Strict):
    text: str = Field(default='你好，很高兴认识你。',min_length=1,max_length=200)
    emotion: Literal['平静','开心','安慰','疑问'] = '平静'
    voice: str = Field(min_length=1,max_length=100)


class Message(Strict):
    text: str = Field(min_length=1, max_length=500)


class TestPlan(Strict):
    start: str
    end: str
    duration: float = Field(default=10, ge=1, le=60)
    seed: int = 1
    asset_id: str | None = None
    category: str | None = '普通说话'
    emotion: str | None = None


class PlaybackAck(Strict):
    epoch: str
    task_id: str
    played_pts: int = Field(ge=0)
    clock_quality: Literal['device_reported', 'estimated', 'simulation']
    fault: str | None = Field(default=None, max_length=200)
