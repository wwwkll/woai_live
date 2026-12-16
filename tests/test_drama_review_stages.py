"""最后检查规则可挂的环节：物理世界整理与生图也有审核，但由工作流步骤执行。

四阶段审核引擎仍只跑写剧本、导演设计、转分镜、写提示词；这两个环节的最后检查
只进规则库配置和派工资料，不参与矩阵/回归。
"""
import pytest

from test_core import client  # noqa: F401
from test_drama_v12 import _rule, ok


def _final_check(client, title, stages):
    return _rule(client, {'kind': 'rule', 'type': '其他规则', 'title': title,
                          'body': title + '正文，按条核对实际交付。',
                          'line': 'rule', 'timing': '交付前检查',
                          'tasks': ['最后检查'], 'review_stages': stages,
                          'scope': ['通用'], 'scope_mode': 'general',
                          'categories': []})


@pytest.mark.parametrize('stage', ['物理世界整理', '生图'])
def test_final_check_rule_keeps_generation_stages(client, stage):
    """规则库能存这两个环节的最后检查，不再被过滤成空。"""
    created = _final_check(client, '%s最后检查' % stage, [stage])
    assert created['review_stages'] == [stage]
    assert created['tasks'] == ['最后检查']
    assert created['timing'] == '交付前检查'
    rows = ok(client, 'GET', '/knowledge')
    row = next(item for item in rows if item['id'] == created['id'])
    assert row['review_stages'] == [stage]


def test_final_check_rejects_unknown_stage_but_keeps_valid(client):
    """未知环节仍被丢弃，合法值保留，不因过滤把整条记录清空。"""
    created = _final_check(client, '混合阶段检查', ['生图', '剪辑'])
    assert created['review_stages'] == ['生图']


def test_rule_library_reports_review_type_by_tasks(client):
    """页面按 tasks 判定类型：新环节的最后检查在列表里仍算最后检查。"""
    _final_check(client, '生图提示词最后检查', ['生图'])
    rows = ok(client, 'GET', '/knowledge')
    row = next(item for item in rows if item['title'] == '生图提示词最后检查')
    assert row['type'] == '其他规则'
    assert '最后检查' in row['tasks']
    assert row['review_stages'] == ['生图']


def test_stage_review_engine_still_only_four_stages(client):
    """四阶段审核引擎不接受生成环节，生图审核不会挤进四阶段装配。"""
    from backend.drama import stage_review
    from backend.drama.service import DramaError, Entity

    created = _final_check(client, '生图成品最后检查', ['生图'])
    with client.service.db.transaction() as db:
        row = db.get(Entity, created['id'])
        assert stage_review.rule_stages(row) == []
        assert stage_review.is_final_check(row) is True
        with pytest.raises(DramaError) as error:
            client.app.state.stage_reviews.build(db, {'stage': '生图', 'line': 'rule'})
    assert '检查阶段只能是' in error.value.message


def test_mcp_schema_lists_generation_stages(client):  # noqa: F811
    """MCP 开工阶段与最后检查环节都覆盖六个工作环节。"""
    from backend.drama.mcp_stdio import QUERY_SCHEMA, WRITE_SCHEMA

    work_stages = ['写剧本', '导演设计', '物理世界整理', '转分镜', '生图', '写提示词']
    assert QUERY_SCHEMA['properties']['stage']['enum'] == work_stages
    description = WRITE_SCHEMA['properties']['review_stages']['description']
    for stage in ('物理世界整理', '生图'):
        assert stage in description


def test_update_review_stages_only(client):
    """只改适用任务也能保存，不必附带其他字段。"""
    created = _final_check(client, '只改适用任务', ['写剧本'])
    updated = ok(client, 'PUT', '/knowledge/%s' % created['id'], {
        'version': created['version'], 'review_stages': ['生图']})
    assert updated['review_stages'] == ['生图']
    rows = ok(client, 'GET', '/knowledge')
    row = next(item for item in rows if item['id'] == created['id'])
    assert row['review_stages'] == ['生图']
