"""Load the short-drama production plan shared by Harness and external agents."""

import hashlib
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from ..config import project_path

PIPELINE_FILE = 'config/drama-pipeline.json'
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]
Key = Annotated[str, StringConstraints(pattern=r'^[a-z][a-z0-9_]*$')]


class PipelineModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)


class Step(PipelineModel):
    id: Key
    name: Text
    role: Literal['创作', '审核', '用户确认', '平台执行']
    unit: Text
    after: list[Key]
    inputs: list[Text] = Field(min_length=1)
    outputs: list[Text] = Field(min_length=1)
    rules: list[Text] = Field(default_factory=list)
    instructions: Text


class Entry(PipelineModel):
    name: Text
    input: Literal['source', 'script', 'director']
    requires: list[Text] = Field(min_length=1)
    start_at: Key
    satisfied: list[Key]


class ReviewPolicy(PipelineModel):
    provider: Literal['deepseek_harness']
    rounds: Literal[1]
    release: Literal['author_self_check']
    reviewer_capacity: int = Field(ge=1)
    concurrent_reviewers: int = Field(ge=1)


class ArtisticExecution(PipelineModel):
    draw: Key
    explore: Key
    text: Key
    library_path: Text
    library_version: Text
    draw_count: int = Field(ge=1)
    max_output_tokens: int = Field(default=32768, ge=1024)


class DirectorExecution(PipelineModel):
    ideas: Key
    analysis: Key
    design: Key
    review: Key
    batches: int = Field(ge=2, le=12)
    reasoning_effort: Text
    artistic: ArtisticExecution | None = None
    document_delivery: list[Literal['ideas', 'artistic_explore', 'artistic_text',
                                    'analysis', 'design', 'release']] = Field(default_factory=list)


class WorldExecution(PipelineModel):
    organize: Key
    review: Key
    reasoning_effort: Text
    document_delivery: list[Literal['world', 'world_revision', 'world_release']] = Field(default_factory=list)
    revision_batch_size: int = Field(default=12, ge=1)


class ProductionExecution(PipelineModel):
    step: Key
    review: Key | None = None
    evidence_review: Key | None = None
    evidence_model_sections: list[Text] = Field(default_factory=lambda: ['1.3', '1.6', '1.7'])
    evidence_comparison_sections: list[Text] = Field(default_factory=list)
    reasoning_effort: Text = 'off'
    model: Text | None = None
    max_output_tokens: int = Field(default=32768, ge=1024)
    batches: int = Field(default=1, ge=1, le=12)
    revision_batch_size: int = Field(default=12, ge=1)


class DispatchPolicy(PipelineModel):
    """派发粒度：分镜按场段或整集写，审核按规则分段或整份一次审。"""
    storyboard: Literal['per_scene', 'whole_episode'] = 'per_scene'
    review: Literal['per_segment', 'full'] = 'per_segment'


class Pipeline(PipelineModel):
    version: Text
    review: ReviewPolicy
    entries: dict[Key, Entry] = Field(min_length=1)
    steps: list[Step] = Field(min_length=1)
    director: DirectorExecution
    world: WorldExecution | None = None
    production: dict[Literal['script', 'storyboard', 'image_plan', 'image_prepare', 'image_review', 'video_prompt'],
                     ProductionExecution] = Field(default_factory=dict)
    chain: list[Literal['script', 'director', 'world', 'storyboard', 'image_plan', 'image_prepare', 'image',
                        'image_review', 'keyframe_confirm', 'video_prompt']] = Field(default_factory=list)
    dispatch: DispatchPolicy = Field(default_factory=DispatchPolicy)

    @model_validator(mode='after')
    def validate_dependencies(self):
        ancestors = {}
        for step in self.steps:
            if step.id in ancestors:
                raise ValueError(f'工序编号重复：{step.id}')
            if set(step.after) - ancestors.keys() or len(set(step.after)) != len(step.after):
                raise ValueError(f'工序 {step.id} 有重复、未知或未排在前面的前置工序')
            ancestors[step.id] = set(step.after).union(*(ancestors[key] for key in step.after))

        input_types = set()
        for name, entry in self.entries.items():
            if entry.input in input_types:
                raise ValueError(f'开工方式 {name} 的输入类型重复：{entry.input}')
            input_types.add(entry.input)
            if entry.start_at not in ancestors:
                raise ValueError(f'开工方式 {name} 引用了未知工序 {entry.start_at}')
            prior = list(ancestors)[:list(ancestors).index(entry.start_at)]
            satisfied = set(entry.satisfied)
            if len(satisfied) != len(entry.satisfied) or not satisfied.issubset(prior):
                raise ValueError(f'开工方式 {name} 的已完成工序重复或不在起点之前')
            implied = ancestors[entry.start_at].union(*(ancestors[key] for key in satisfied))
            if not implied.issubset(satisfied):
                raise ValueError(f'开工方式 {name} 缺少必须已完成的前置工序')
        director_steps = [self.director.ideas, self.director.analysis, self.director.design, self.director.review]
        director_roles = ['创作', '创作', '创作', '审核']
        if self.director.artistic:
            artistic = self.director.artistic
            director_steps[1:1] = [artistic.draw, artistic.explore, artistic.text]
            director_roles[1:1] = ['平台执行', '创作', '创作']
        roles = {step.id: step.role for step in self.steps}
        if len(set(director_steps)) != len(director_steps) or [roles.get(key) for key in director_steps] != director_roles:
            raise ValueError('导演执行配置的工序、角色或审核定义不完整')
        if any(previous not in ancestors[current] for previous, current in zip(director_steps, director_steps[1:])):
            raise ValueError('导演工序依赖必须覆盖设计提升、分析、正式设计及审核')
        if not any(entry.input == 'script' and entry.start_at == self.director.ideas
                   for entry in self.entries.values()):
            raise ValueError('采用剧本的起点必须是导演设计提升')
        if self.world is not None:
            organize, review = self.world.organize, self.world.review
            if roles.get(organize) != '创作' or roles.get(review) != '审核':
                raise ValueError('物理世界执行配置需要一个整理工序和一个审核工序')
            if self.director.review not in ancestors[organize] or organize not in ancestors[review]:
                raise ValueError('物理世界工序必须承接导演审核并在整理后审核')
            by_id = {step.id: step for step in self.steps}
            if len(by_id[organize].outputs) != 2 or len(set(by_id[organize].outputs)) != 2:
                raise ValueError('物理世界整理必须分别交付资产记录和本集变化与待确认项')
            if not any(entry.input == 'director' and entry.start_at == organize for entry in self.entries.values()):
                raise ValueError('采用导演稿的起点必须是物理世界整理')
        for name, plan in self.production.items():
            if roles.get(plan.step) != '创作':
                raise ValueError(f'{name} 的执行工序必须是创作')
            if plan.review is not None and (roles.get(plan.review) != '审核' or plan.step not in ancestors[plan.review]):
                raise ValueError(f'{name} 的审核工序必须依赖本项创作')
            if plan.evidence_review is not None and (name != 'image_prepare' or not plan.review
                    or roles.get(plan.evidence_review) != '审核' or plan.step not in ancestors[plan.evidence_review]
                    or plan.evidence_review not in ancestors[plan.review]):
                raise ValueError('白模与摆位审核须位于备图和生图提示词审核之间')
            if plan.evidence_review is not None and (len(next(step.rules for step in self.steps
                    if step.id == plan.evidence_review)) != 2 or not plan.evidence_model_sections):
                raise ValueError('白模与摆位审核须依次配置主白模及摆位规则，以及主白模检查章节')
            if any(len(set(sections)) != len(sections)
                   for sections in (plan.evidence_model_sections, plan.evidence_comparison_sections)):
                raise ValueError('白模与摆位审核的检查章节不可重复')
        if self.chain:
            order = {key: index for index, key in enumerate(self.chain)}
            if len(order) != len(self.chain) or any(key not in order for key in (*self.production, 'director', 'world')):
                raise ValueError('连续制作顺序存在重复或遗漏的工序')
            stage_ids = {key: plan.step for key, plan in self.production.items()}
            stage_ids.update(director=self.director.ideas, world=self.world.organize if self.world else 'world',
                             image='image', image_review='image_review', keyframe_confirm='keyframe_confirm')
            for previous, current in zip(self.chain, self.chain[1:]):
                if stage_ids[previous] not in ancestors.get(stage_ids[current], set()):
                    raise ValueError(f'连续制作顺序未满足{current}的前置工序')
        return self

    def export(self):
        data = self.model_dump(mode='json')
        encoded = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        return {'schema_version': 1, 'fingerprint': hashlib.sha256(encoded.encode('utf-8')).hexdigest(),
                **data}


def load_pipeline():
    path = project_path(PIPELINE_FILE)
    try:
        return Pipeline.model_validate_json(path.read_bytes())
    except (OSError, ValueError) as exc:
        raise ValueError(f'无法加载短剧工作流配置 {PIPELINE_FILE}：{exc}') from exc
