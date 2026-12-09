# -*- coding: utf-8 -*-
"""生图执行脚本（第01集 场01 高三6班教室）

按《生图需求清单.md》执行 H3-Image 关键帧与备图生成。
本轮只交脚本，不连接 ComfyUI、不提交任何任务；只允许语法检查。

功能：
  1. 按需求清单逐条提交，保存每条的状态、实际结果或失败原因；
  2. 续跑时按状态跳过已完成与等待中的需求；
  3. 用户指定重出时把该条设回待提交，新结果存新版本，旧版本保留；
  4. ComfyUI 地址可通过环境变量、命令行参数或本文件默认值配置。

清单与脚本的关系：
  需求编号、提示词、参考图、尺寸、种子与运行状态口径与《生图需求清单.md》一致。
  修改清单后须同步本文件 REQUESTS 中的对应条目，两侧不一致时以清单为准并暂停该条。
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib import error, parse, request

# ---------------------------------------------------------------------------
# 一、配置段
# ---------------------------------------------------------------------------

DEFAULT_COMFY_URL = "http://127.0.0.1:8190"

CONFIG: Dict[str, Any] = {
    # ComfyUI 地址：命令行 --comfy-url > 环境变量 COMFYUI_BASE_URL > 默认值
    "comfy_url": os.environ.get("COMFYUI_BASE_URL", DEFAULT_COMFY_URL).rstrip("/"),
    # 工作流模板（ComfyUI 导出的 API 格式 JSON）；未配置时拒绝提交
    # 使用《H3Image工作流》第 11 节通用模板对应的本机实际文件；参考图按该节动态追加节点
    "workflow_template": os.environ.get(
        "H3_WORKFLOW_TEMPLATE",
        "doc/实测结果/2026-12-02_爽剧2_全链仿真第三轮/过程记录/B01_H3Image_API工作流.json",
    ),
    # 工作流节点映射：已按上述实际模板核对
    "nodes": {
        "prompt": "4",          # MiniMaxH3ImageConditioning：提示词与宽高
        "seed": "6",            # KSampler：种子
        "image_node_start": 20,  # 参考图 LoadImage 节点从 20 起动态追加
    },
    "keys": {
        "prompt": "prompt",
        "width": "width",
        "height": "height",
        "seed": "seed",
        "image": "image",
    },
    # 结果与状态目录：按实测批次素材约定放在 temp 下，不入库
    "output_root": os.environ.get(
        "H3_OUTPUT_ROOT",
        "temp/实测结果素材/2026-12-02_爽剧2_全链仿真第四轮/生图结果",
    ),
    "state_file": os.environ.get(
        "H3_STATE_FILE",
        "temp/实测结果素材/2026-12-02_爽剧2_全链仿真第四轮/生图结果/状态.json",
    ),
    "poll_interval": 3,      # 秒；只查 ComfyUI 任务状态，不查数据库
    "job_timeout": 900,      # 秒；单条任务最长等待
    "request_timeout": 60,   # 秒；单次 HTTP 请求超时
}

SCENE = {
    "id": "shuangju2-s01-classroom",
    "name": "场01 高三6班教室",
    "seed": 20261202,
    "width": 2560,
    "height": 1440,
    "white_model_version": "本地 v1（未接白模 MCP、未提交、未检查）",
}

# 状态取值：待提交、排队中、已出图、失败、等待、已确认
STATUS_READY = "待提交"
STATUS_QUEUED = "排队中"
STATUS_DONE = "已出图"
STATUS_FAILED = "失败"
STATUS_WAITING = "等待"
STATUS_CONFIRMED = "已确认"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def log(message: str) -> None:
    print("[%s] %s" % (now_text(), message), flush=True)


# ---------------------------------------------------------------------------
# 二、清单数据段（与《生图需求清单.md》逐条对应）
# ---------------------------------------------------------------------------

OUTPUT_REL = {
    "SG-B01": "备图/SG-B01_严东兴定妆照",
    "SG-B02": "备图/SG-B02_孟超定妆照",
    "SG-B03": "备图/SG-B03_孟超睡痕最深",
    "SG-B04": "备图/SG-B04_孟超睡痕变浅",
    "SG-B05": "备图/SG-B05_群体校服",
    "SG-B06": "场地图/SG-B06_教室白模母版",
    "SG-B07": "场地图/SG-B07_讲台侧后",
    "SG-B08": "场地图/SG-B08_窗侧过道看第六排",
    "SG-B09": "场地图/SG-B09_后方高位",
    "SG-B10": "场地图/SG-B10_桌前偏门侧",
    "SG-B11": "场地图/SG-B11_正前方",
    "SG-B12": "场地图/SG-B12_越肩",
    "SG-B13": "场地图/SG-B13_同轴侧移落点",
    "SG-B14": "场地图/SG-B14_门侧略低",
    "SG-B15": "备图/SG-B15_合金战刀",
    "SG-B16": "备图/SG-B16_颅骨完整态",
    "SG-B17": "备图/SG-B17_颅骨碎裂态",
    "SG-B18": "备图/SG-B18_教材教案笔记笔袋",
    "SG-S01": "小样/SG-S01_群体帧_S02",
    "SG-S02": "小样/SG-S02_同人机位一_S01",
    "SG-S03": "小样/SG-S03_同人机位二_S13",
    "SG-S04": "小样/SG-S04_后续帧_S14",
}

# 参考图：source 为已有文件（相对仓库根）或另一需求编号（取其最新成品）
REQUESTS: List[Dict[str, Any]] = [
    {
        "id": "SG-B01",
        "title": "严东兴定妆照",
        "route": "H3",
        "shot": "档案用图（S01—S17）",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实棚拍人物定妆照，横版纯色浅灰背景。左侧是一个约四十五岁中国男性的正面大头特写："
            "方脸、下颌宽、皮肤黝黑近古铜、浓眉大眼、短寸头，正对镜头，表情中性，发际线、眼睛与下颌清楚可见。"
            "右侧依次是同一人的正面、九十度左侧面、背面全身视图，头到脚完整入画，站直，双臂自然下垂。"
            "四个视图穿同一件深色短袖作训衬衫（近黑深军绿）、黑色作训长裤、黑色皮带、黑色作战靴；"
            "身高约一米八五、肩宽体壮，手大、指节粗。四个视图的脸型、肤色、发型、服装和棚灯方向一致。"
            "画面无文字、无水印、无边框和格线。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-B02",
        "title": "孟超定妆照",
        "route": "H3",
        "shot": "档案用图（S01—S17）",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实棚拍人物定妆照，横版纯色浅灰背景。左侧是一个约十七岁中国男生的正面大头特写："
            "脸型偏长、颧骨明显、肤色偏黄、短碎发且头发有些乱，正对镜头，表情中性，五官与发际线清楚可见。"
            "右侧依次是同一人的正面、九十度左侧面、背面全身视图，头到脚完整入画，站直，双臂自然下垂。"
            "四个视图穿同一件白色短袖校服，校服是蓝色翻领与蓝色袖口，下装深蓝色校服长裤、白色运动鞋；"
            "身高约一米七五、身形偏瘦。四个视图的脸型、发型乱度、校服蓝边和棚灯方向一致。"
            "画面无文字、无水印、无边框和格线。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-B03",
        "title": "孟超睡痕最深妆面",
        "route": "H3",
        "shot": "档案用图（S04、S05、S09 起点）",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [{"source": "SG-B02", "use": "脸、发型、校服"}],
        "ref_noise": 12,
        "prompt": (
            "图1 提供同一个十七岁男生的脸型、发际线、肤色、发型和白色短袖校服。"
            "仍按左侧正面大头照、右侧正、侧、背全身三视图的布局生成，四个视图保持图1 的长相、服装与视角，画面锐利清晰。"
            "本张增加刚睡醒的状态：左脸颊与颧骨上一道深红色压痕，是被自己的左小臂压出来的睡痕；"
            "压痕只在左脸颊与颧骨，一条连续痕迹，不跨过鼻梁、不延伸到右脸或额头，压痕凹处自带细影；"
            "头发干燥略乱、根根分明，校服干净微皱、无汗湿；表情困倦，双眼半睁。"
            "纯色浅灰背景，画面无文字、无水印、无边框和格线。"
        ),
        "note": "参考生图，依赖 SG-B02；参考图先加 σ=12 噪声再传入",
    },
    {
        "id": "SG-B04",
        "title": "孟超睡痕变浅妆面",
        "route": "H3",
        "shot": "档案用图（S09—S17）",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [{"source": "SG-B02", "use": "身份与校服"}],
        "ref_noise": 12,
        "prompt": (
            "图1 提供同一个十七岁男生的脸型、发际线、肤色、发型和白色短袖校服。"
            "仍按左侧正面大头照、右侧正、侧、背全身三视图的布局生成，四个视图保持图1 的长相、服装与视角，画面锐利清晰。"
            "本张是同一人睡痕变浅的状态：左脸颊与颧骨只留一道淡红色浅印，比刚睡醒时窄而软，"
            "只在左脸颊中段与颧骨，不跨过鼻梁、不延伸到右脸；额角有一道被手按出的浅红指印；"
            "头发干燥略乱，校服干净微皱、无汗湿。"
            "纯色浅灰背景，画面无文字、无水印、无边框和格线。"
        ),
        "note": "参考生图，依赖 SG-B02；压痕位置用文字描述，不再叠 SG-B03；参考图先加 σ=12 噪声再传入",
    },
    {
        "id": "SG-B05",
        "title": "群体学生校服定妆照",
        "route": "H3",
        "shot": "档案用图（群体镜）",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实棚拍学生校服参考图，横版纯色浅灰背景。画面并排站立六名中国高中生，三男三女，"
            "正面全身，头到脚完整入画，站直，双臂自然下垂；另在画面下缘加一排同款校服的近景细节。"
            "六人年龄十六到十八岁，身高与胖瘦各不相同，发型为普通学生短发或扎起的长发。"
            "六人穿同一套夏季校服：白色短袖校服，蓝色翻领、蓝色袖口，下装深蓝色校服长裤、白色运动鞋。"
            "均匀棚灯，四个角度都能看清衣领、袖口与裤型。画面无文字、无水印、无边框和格线。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-B15",
        "title": "合金战刀道具图",
        "route": "H3",
        "shot": "S01—S03、S10—S17",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实道具参考图，深灰纯色背景。画面平放一把单刃直刀：全长约六十厘米，刀身平直略弯、刀尖斜切，"
            "银灰合金钢表面有细密磨损与几处小缺口，刀柄缠黑色防滑绳，刀背靠近护手处有一道被磨亮的压痕。"
            "刀的左侧是整刀正视，右侧是同一把刀斜四十五度的视图，另在画面右下附一只成年男性的右手握住刀柄的比例图。"
            "均匀棚灯，看清刀身、刀柄与握持比例。画面无文字、无水印。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-B16",
        "title": "怪兽颅骨完整态道具图",
        "route": "H3",
        "shot": "S02、S10—S15、S14 眼窝",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实道具参考图，深灰纯色背景。画面中央是一具狰狞的兽头骨标本：骨白偏黄，表面有干燥的骨纹与细裂纹，"
            "带上下颌与外露獠牙，眼窝大而深、内腔深黑。尺寸约高二十五厘米、宽二十厘米、前后深二十二厘米。"
            "画面分四组：正面、九十度侧面、眼窝特写、一只成年男性左手托住整具颅骨的比例图；"
            "眼窝特写里能看清眼窝内径约四厘米，能框住一只人眼。均匀棚灯，骨面质感清楚。画面无文字、无水印。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-B17",
        "title": "颅骨碎裂态与碎骨屑",
        "route": "H3",
        "shot": "S16、S17",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [{"source": "SG-B16", "use": "形制与骨色"}],
        "prompt": (
            "图1 提供这具兽头骨标本的形制、骨色、眼窝与獠牙。本张是同一具颅骨被一只手收指捏碎后的状态："
            "颅骨从一侧骨缝裂开，碎成数块大小不一的骨片，碎屑与骨粉落在下方的桌面上，一滴汗落在碎骨上把骨屑黏住；"
            "被握的左手张开，碎骨刚从掌心落下。骨色、眼窝与獠牙与图1 一致。"
            "画面左侧是碎裂前一瞬的完整颅骨，右侧是碎裂后的碎骨与落桌状态，两态并排对照。"
            "深灰纯色背景，均匀棚灯。画面无文字、无水印。"
        ),
        "note": "参考生图，依赖 SG-B16",
    },
    {
        "id": "SG-B18",
        "title": "教材、教案、笔记、笔袋道具图",
        "route": "H3",
        "shot": "S01、S04、S09—S12、S16、S17",
        "frame": "备图",
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [],
        "prompt": (
            "一张写实校园道具参考图，深灰桌面俯拍。画面里平放四件物品，彼此分开、互不遮挡。"
            "左侧是一本十六开教材摊开，封面深蓝色，内页印着刀法力矩与公式的插图，字迹不要求可读。"
            "中上是一叠微黄的 A4 教案纸，左侧装订，首页有手写批注和红笔圈画。"
            "中下是一本横开 B5 笔记本摊开，左页用铅笔绘着怪兽甲壳的受力示意图，右页有红色笔迹的批注痕迹。"
            "右侧是一个深蓝色布质拉链笔袋，拉链拉合，旁边并排三支笔。"
            "均匀棚灯，纸面与布面质感清楚。画面无文字、无水印。"
        ),
        "note": "文生图，无参考",
    },
    {
        "id": "SG-S01",
        "title": "小样 A 群体帧（S02）",
        "route": "H3",
        "shot": "S02 帧序1",
        "frame": 1,
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [
            {"source": "SG-B09", "use": "本机位几何与摆位"},
            {"source": "SG-B01", "use": "严东兴长相与服装"},
            {"source": "SG-B02", "use": "孟超长相与服装"},
            {"source": "SG-B05", "use": "群体校服"},
            {"source": "SG-B15", "use": "战刀形制"},
            {"source": "SG-B16", "use": "颅骨形制"},
        ],
        "prompt": (
            "图1 是一间高三教室的空间结构参考图，镜头在教室后方偏窗侧的高位朝讲台方向俯看，"
            "画面里所有东西都是占位用的方块和人形，请完全按图1 的相机位置、透视和物体位置，重画成一张真实的电影剧照：\n"
            "中国县城中学的高三教室，午后。白色乳胶漆墙面、浅灰绿色墙裙、灰色水磨石地面，深绿色黑板横贯前方那面墙；"
            "左墙是整排四樘白框推拉窗，窗外是过曝的午后白光；窗框把光切成条状落在窗侧过道和第五、六排桌面上，"
            "讲台与前三排落在窗框和讲台的阴影里；天花板下四台吊扇在转，四盏日光灯关着。\n"
            "图1 前方偏门侧那块抬高的长条台子的位置是讲台；讲台靠黑板偏门侧那个方盒的位置是讲桌，"
            "桌面上摊着一本深蓝封面教材，教材下压着一叠微黄教案；讲台后面那面墙上是整块深绿黑板，板面有粉笔写的公式痕迹。"
            "画面里每一块成排的桌形块的位置是一张双人木课桌，四列六排共二十四张；"
            "全班四十人全部面朝讲台方向趴在课桌上，头枕手臂、头顶指向黑板方向，没有任何人侧躺、转体、反着坐、面朝窗户或面朝镜头；"
            "穿夏季校服短袖，绝大多数把上半身伏在桌面上、肩背随呼吸起伏；"
            "画面左侧靠窗那一列、最后一排第一张桌的位置，左下缘靠窗半撑的男生是孟超，按图3 定妆照，"
            "身体面朝讲台方向、脸偏向窗侧；他半撑在桌上、上身前倾离桌、一只手撑在桌沿，他的脸正落在过曝的窗光里。"
            "窗侧过道里、第五与第六排之间那个人形的位置站着一个成年男性：站在窗侧过道、举颅骨持战刀的成年男性是教师严东兴，"
            "按图2 严东兴定妆照着深灰色短袖衬衫、深色长裤；他是教师不是学生；除他之外穿校服的都是学生，"
            "校服一律按图4 群体校服定妆照的白色蓝领样式；"
            "他侧身朝向靠窗最后一排，右手在身侧握着一把银灰色短刀、刀尖朝斜下，左手举着一具骨白色的兽头骨标本；"
            "他的额角与鬓角有汗，前襟被汗洇深一片。最近的几名学生身体刚转过来，手里停在半空的笔和停在半空的作业本保持原样；"
            "讲桌与第一排靠窗桌角的位置还保留着教案、摊开的教材、摊开的笔记和一支铅笔。\n"
            "图1 里所有方块和人形都要变成真实的物体和真人，画面里不能保留任何方块或纯色人形。\n"
            "男教师的脸和发型严格照图2，服装照图2，只锁长相和服装，不要照搬图2 的构图和背景。"
            "半撑在桌上的白衣学生的脸与发型照图3，校服照图3，只锁长相和服装，不要照搬图3 的构图和背景。"
            "画面里其他学生的校服款式照图4。男教师右手的短刀形制照图5，左手的兽头骨照图6。\n"
            "后墙与墙上的挂钟、横幅在镜头背后，不进入画面；门外走廊在画面之外；黑板上的字迹不由模型写成可读文字。"
        ),
        "note": "6 张参考，超过默认三张，先做单镜验证",
    },
    {
        "id": "SG-S02",
        "title": "小样 B 同人机位一（S01 起幅）",
        "route": "H3",
        "shot": "S01 帧序1",
        "frame": 1,
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [
            {"source": "SG-B07", "use": "本机位几何与摆位"},
            {"source": "SG-B05", "use": "群体学生校服定妆照"},
            {"source": "SG-B01", "use": "严东兴长相与服装"},
            {"source": "SG-B15", "use": "战刀形制"},
            {"source": "SG-B16", "use": "颅骨形制"},
        ],
        "prompt": (
            "图1 是一间高三教室的空间结构参考图，镜头在靠门一侧的过道上方、视线略高于讲台桌面，朝讲台与黑板左半看，"
            "画面里所有东西都是占位用的方块和人形，请完全按图1 的相机位置、透视和物体位置，重画成一张真实的电影剧照：\n"
            "中国县城中学的高三教室，午后。白色乳胶漆墙面、浅灰绿色墙裙、灰色水磨石地面，深绿色黑板；"
            "讲台与前三排落在窗框和讲台的阴影里，暗而闷；画面左缘是窗墙的白框推拉窗和窗外过曝的白光，粉笔灰在光柱里浮动。\n"
            "图1 前方那块抬高的长条台子的位置是讲台；讲台靠黑板偏门侧那个方盒的位置是讲桌，"
            "桌面上摊着一本深蓝封面教材、下面压着一叠微黄教案；讲台后面墙上是深绿黑板，本帧只看到黑板的左半，板面有粉笔公式痕迹。"
            "讲台前偏门侧那个人形的位置站着一个约四十五岁、身高约一米八五、肩宽体壮的男教师，身体正对全班、侧背朝向镜头："
            "他右手在身侧举着一把银灰色短刀、刀尖朝斜下，左手把一具骨白色的兽头骨标本举到与自己脸齐高，正在比对；"
            "他的额角与鬓角有汗，前襟被汗洇深一片。他侧后方的身体与后脑占画面右侧三分之一，正脸不朝向镜头。"
            "画面左缘、靠窗第一排桌角的位置摊着一本笔记，左页有铅笔绘的甲壳受力图，旁边放着一支铅笔。\n"
            "图1 里所有方块和人形都要变成真实的物体和真人，画面里不能保留任何方块或纯色人形。\n"
            "男教师的脸和发型严格照图3，服装照图3，只锁长相和服装，不要照搬图3 的构图和背景。"
            "学生校服一律按图2 的白色蓝领样式，不得穿灰色教师服装。右手的短刀形制照图4，左手的兽头骨照图5。\n"
            "画面下缘与中景有前两排学生的背影，全部面朝讲台伏案，近景学生姿态与 SG-S01 同一口径："
            "全班四十人全部面朝讲台方向趴在课桌上，头枕手臂、头顶指向黑板方向，没有任何人侧躺、转体、反着坐、面朝窗户或面朝镜头；"
            "门墙与木门、后墙与挂钟横幅都在取景之外；"
            "黑板以左半为主体，严东兴侧后最多带进右半西端一小段，不出现完整右半板面；黑板上的字迹不由模型写成可读文字。"
        ),
        "note": "5 张参考，超过默认三张，先做单镜验证",
    },
    {
        "id": "SG-S03",
        "title": "小样 C 同人机位二（S13 越肩）",
        "route": "H3",
        "shot": "S13 帧序1",
        "frame": 1,
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [
            {"source": "SG-B12", "use": "本机位几何与摆位"},
            {"source": "SG-B01", "use": "严东兴长相与服装"},
            {"source": "SG-B02", "use": "孟超肩部与后脑"},
            {"source": "SG-B16", "use": "颅骨形制与眼窝"},
        ],
        "prompt": (
            "图1 是一间高三教室第六排靠窗座位一带的空间结构参考图，"
            "镜头在靠窗那排第一张桌的右后方、越过一个坐着学生的右肩朝窗侧看，"
            "画面里所有东西都是占位用的方块和人形，请完全按图1 的相机位置、透视和物体位置，重画成一张真实的电影剧照：\n"
            "中国县城中学的高三教室，午后。白色乳胶漆墙面、浅灰绿色墙裙；"
            "背景是整排白框推拉窗与窗外过曝的白光，窗框在过曝里只剩轮廓；室内没有开灯。\n"
            "图1 画面下方那块桌形块的位置是双人木课桌，桌面上摊着一本教材；"
            "桌前那个坐着的人形的位置是一个十七岁男生，本帧只看到他的右肩、后颈和乱发，在画面右下前景、离镜头最近，他的脸不朝向镜头。"
            "他左前方、靠窗过道那个人形的位置站着一个约四十五岁、身高约一米八五、肩宽体壮的男教师，身体前倾朝向这个男生："
            "他半逆光，脸在阴影里，只有眼睛有光；他扬着眉毛，左手在胸前握着一具骨白色的兽头骨标本、手指正在收拢，"
            "右手垂在身侧握着一把银灰色短刀；他的额角与鬓角有汗，前襟被汗洇深一片。\n"
            "图1 里所有方块和人形都要变成真实的物体和真人，画面里不能保留任何方块或纯色人形。\n"
            "男教师的脸和发型严格照图2，服装照图2，只锁长相和服装，不要照搬图2 的构图和背景。"
            "前景这个男生的肩部、后颈与乱发照图3，只锁发型、肤色与校服肩部，不要照搬图3 的构图和背景。"
            "男教师左手的兽头骨形制与眼窝照图4。\n"
            "这个男生的脸不进画面；画面中的学生（孟超与同桌）身体全部面朝讲台方向，正坐或伏案，脸只允许偏向窗侧，没有人面朝窗户坐；前景是孟超的后脑与右肩，他面朝讲台；他的同桌在画面右缘同一排座位、只入画为面朝讲台的伏案背影（与 SG-S01 同一口径：面朝讲台、头枕手臂、头顶指向黑板，无侧躺反坐面窗），同桌的脸不进入画面；黑板、讲台、门墙与木门、后墙都在取景之外；画面里不出现可读文字。"
        ),
        "note": "4 张参考，超过默认三张，先做单镜验证",
    },
    {
        "id": "SG-S04",
        "title": "小样 D C 机位后续帧（S14 落点）",
        "route": "H3",
        "shot": "S14 帧序1",
        "frame": 1,
        "size": [2560, 1440],
        "seed": SCENE["seed"],
        "refs": [
            {"source": "SG-S03", "use": "上一帧与本机位构图"},
            {"source": "SG-B02", "use": "孟超眼部与手"},
            {"source": "SG-B16", "use": "颅骨眼窝尺寸与骨面"},
        ],
        "prompt": (
            "这是同一间教室、同一条轴线上、比上一帧略降并贴近的下一个瞬间。画面里的窗、桌椅排数、光向都不变。\n"
            "参考图1 是上一帧；参考图2 是这个十七岁男生的长相与服装；参考图3 是这具兽头骨标本的形制与眼窝尺寸。"
            "图2 与图3 只取长相、服装与形制，不要照搬它们的构图和背景。\n"
            "男教师把骨白色的兽头骨举到两人之间、与这个男生视线同高：颅骨的空眼窝在画面前景框住男生的一只眼睛，"
            "眼窝内壁深黑，男生眼里映着那个空洞；男生在椅子上微微仰起，一只手抬到额角挠头，手指刚碰到头发；"
            "他张着嘴，嘴唇动了一下。男教师握骨的手在画面边缘，身体仍前倾。\n"
            "其余不变：两人仍在第六排第一列桌前，男生穿白色短袖校服，教师穿深色短袖作训衬衫，教师右手垂着的短刀保持上一帧的位置。\n"
            "写实电影质感实拍照片，真人肤质、毛孔与汗，不是三维渲染、不是插画。\n"
            "这个男生的另一只眼与整张脸不进入画面；男教师的脸不进入画面；"
            "画面里的学生身体全部面朝讲台方向，正坐或伏案，脸只允许偏向窗侧，没有人面朝窗户坐，前景孟超身体面朝讲台；"
            "黑板、讲台、门墙与木门、后墙都在取景之外；两人背后其余学生只在景深外作模糊伏案背影（与 SG-S01 同一口径：面朝讲台、头枕手臂、头顶指向黑板），不出现侧躺反坐面窗姿态，无清晰的脸；画面里不出现可读文字。"
        ),
        "note": "3 张参考；依赖 SG-S03 成品；机位短距侧移待确认",
    },
]

# 场地图需求由白模工作台执行，不进入 H3 提交批次
BLOCKOUT_REQUESTS: List[Dict[str, Any]] = [
    {"id": "SG-B06", "title": "教室白模母版", "note": "本地已建，未接白模 MCP、未提交、未检查"},
    {"id": "SG-B07", "title": "讲台侧后摆位截图", "note": "现有 c2 未验收，需重渲并摆人"},
    {"id": "SG-B08", "title": "窗侧过道看第六排摆位截图", "note": "现有 c3 未验收，需重渲并摆人"},
    {"id": "SG-B09", "title": "后方偏窗侧高位摆位截图", "note": "缺图，需补渲"},
    {"id": "SG-B10", "title": "桌前偏门侧摆位截图（起幅＋落点）", "note": "缺图，需补渲两张"},
    {"id": "SG-B11", "title": "第六排第一列正前方摆位截图", "note": "缺图，需补渲"},
    {"id": "SG-B12", "title": "第六排第一列桌侧越肩摆位截图", "note": "缺图，需补渲"},
    {"id": "SG-B13", "title": "S13 同轴侧移落点摆位截图", "note": "缺图，需补渲；D 路备用"},
    {"id": "SG-B14", "title": "门侧略低固定关系摆位截图", "note": "缺图，需补渲"},
]


def all_requests() -> List[Dict[str, Any]]:
    return REQUESTS + BLOCKOUT_REQUESTS


def find_request(req_id: str) -> Dict[str, Any]:
    for item in all_requests():
        if item["id"] == req_id:
            return item
    raise KeyError("未知需求编号：%s" % req_id)


# ---------------------------------------------------------------------------
# 三、状态记录段
# ---------------------------------------------------------------------------


def output_dir(req: Dict[str, Any]) -> Path:
    return Path(CONFIG["output_root"]) / OUTPUT_REL[req["id"]]


def state_path() -> Path:
    return Path(CONFIG["state_file"])


def load_state() -> Dict[str, Any]:
    path = state_path()
    if not path.exists():
        return {"scene": SCENE, "requests": {}}
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    data.setdefault("scene", SCENE)
    data.setdefault("requests", {})
    return data


def save_state(state: Dict[str, Any]) -> None:
    path = state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)
    tmp.replace(path)


def entry_for(state: Dict[str, Any], req_id: str) -> Dict[str, Any]:
    entry = state["requests"].setdefault(
        req_id,
        {
            "status": STATUS_READY,
            "version": 0,
            "attempts": [],
            "updated": now_text(),
        },
    )
    return entry


def set_status(state: Dict[str, Any], req_id: str, status: str, **extra: Any) -> None:
    entry = entry_for(state, req_id)
    entry["status"] = status
    entry["updated"] = now_text()
    entry.update(extra)
    save_state(state)
    log("%s -> %s" % (req_id, status))


def latest_result(state: Dict[str, Any], req_id: str) -> Optional[Path]:
    entry = state["requests"].get(req_id) or {}
    for attempt in reversed(entry.get("attempts", [])):
        if attempt.get("status") == STATUS_DONE and attempt.get("file"):
            path = Path(attempt["file"])
            if path.exists():
                return path
    return None


def resolve_ref_path(state: Dict[str, Any], source: str) -> Optional[Path]:
    """参考图 source 为需求编号时取该条最新成品；否则按仓库相对路径取文件。"""
    if source.startswith("SG-"):
        return latest_result(state, source)
    path = Path(source)
    return path if path.exists() else None


def make_noisy_ref(path: Path, sigma: int) -> Path:
    """参考图加高斯噪声后再上传：逐通道噪声，避免生成品复制参考的油润质感。"""
    from PIL import Image, ImageChops

    img = Image.open(path).convert("RGB")
    chans = [Image.effect_noise(img.size, float(sigma)) for _ in range(3)]
    noise = Image.merge("RGB", chans)
    out = ImageChops.add(img, noise, 1.0, -128)
    target = path.with_name("%s_噪%d.png" % (path.stem, sigma))
    out.save(target)
    return target


def check_inputs(req: Dict[str, Any], state: Dict[str, Any]) -> Tuple[bool, List[str]]:
    """检查本需求全部参考图是否可用；缺任何一张都不许提交。"""
    missing: List[str] = []
    for ref in req.get("refs", []):
        path = resolve_ref_path(state, ref["source"])
        if path is None:
            missing.append(ref["source"])
    if req.get("route") == "blockout":
        missing.append("白模工作台（非 ComfyUI 路线，本脚本不执行）")
    return (not missing, missing)


# ---------------------------------------------------------------------------
# 四、提交段
# ---------------------------------------------------------------------------


def http_json(method: str, url: str, payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = request.Request(url, data=data, headers=headers, method=method)
    with request.urlopen(req, timeout=CONFIG["request_timeout"]) as resp:
        body = resp.read().decode("utf-8")
    return json.loads(body) if body else {}


def http_multipart(url: str, file_path: Path) -> Dict[str, Any]:
    boundary = "----h3boundary" + uuid.uuid4().hex
    mime = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
    head = (
        "--%s\r\nContent-Disposition: form-data; name=\"image\"; filename=\"%s\"\r\n"
        "Content-Type: %s\r\n\r\n" % (boundary, file_path.name, mime)
    ).encode("utf-8")
    tail = ("\r\n--%s--\r\n" % boundary).encode("utf-8")
    body = head + file_path.read_bytes() + tail
    req = request.Request(
        url,
        data=body,
        headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary},
        method="POST",
    )
    with request.urlopen(req, timeout=CONFIG["request_timeout"]) as resp:
        return json.loads(resp.read().decode("utf-8"))


def upload_reference(file_path: Path) -> str:
    endpoint = CONFIG["comfy_url"] + "/upload/image"
    result = http_multipart(endpoint, file_path)
    name = result.get("name") or file_path.name
    subfolder = result.get("subfolder") or ""
    return "%s/%s" % (subfolder, name) if subfolder else name


def build_workflow(
    req: Dict[str, Any], uploaded: List[str]
) -> Dict[str, Any]:
    template_path = Path(CONFIG["workflow_template"])
    if not template_path.exists():
        raise FileNotFoundError("工作流模板不存在：%s" % template_path)
    with template_path.open("r", encoding="utf-8") as handle:
        workflow = json.load(handle)

    nodes = CONFIG["nodes"]
    keys = CONFIG["keys"]

    prompt_node = workflow[nodes["prompt"]]["inputs"]
    prompt_node[keys["prompt"]] = req["prompt"]
    prompt_node[keys["width"]] = req["size"][0]
    prompt_node[keys["height"]] = req["size"][1]

    seed_node = workflow[nodes["seed"]]["inputs"]
    seed_node[keys["seed"]] = req["seed"]

    # 清掉模板自带的参考图连接，按本次实际参考图重建，避免把模板原素材带进本轮
    for key in list(prompt_node.keys()):
        if key == "images" or key.startswith("images.image_"):
            prompt_node.pop(key, None)

    start = int(nodes["image_node_start"])
    for index, name in enumerate(uploaded):
        node_id = str(start + index)
        workflow[node_id] = {
            "class_type": "LoadImage",
            "inputs": {keys["image"]: name},
        }
        prompt_node["images.image_%d" % index] = [node_id, 0]
    return workflow


def submit_prompt(workflow: Dict[str, Any]) -> str:
    endpoint = CONFIG["comfy_url"] + "/prompt"
    payload = {"prompt": workflow, "client_id": "shuangju2-s01-" + uuid.uuid4().hex[:8]}
    result = http_json("POST", endpoint, payload)
    prompt_id = result.get("prompt_id")
    if not prompt_id:
        raise RuntimeError("ComfyUI 未返回 prompt_id：%s" % json.dumps(result, ensure_ascii=False))
    return prompt_id


def run_one(req: Dict[str, Any], state: Dict[str, Any], dry_run: bool = False) -> None:
    req_id = req["id"]
    entry = entry_for(state, req_id)

    if entry["status"] in (STATUS_DONE, STATUS_CONFIRMED):
        log("%s 已出图，跳过" % req_id)
        return
    if entry["status"] == STATUS_QUEUED and entry.get("job_id"):
        log("%s 已在队列，本次只取回，不重复提交" % req_id)
        return
    if entry["status"] == STATUS_WAITING and not dry_run:
        ok_now, missing_now = check_inputs(req, state)
        if not ok_now:
            log("%s 状态为等待，跳过（缺资料不得提交）" % req_id)
            return
        # 依赖已补齐，解除等待并按正常流程继续

    ok, missing = check_inputs(req, state)
    if not ok:
        if dry_run:
            log("%s 预演：缺项 %s，未提交（不改状态）" % (req_id, "、".join(missing)))
            return
        set_status(state, req_id, STATUS_WAITING, missing=missing, reason="缺参考图或路线不支持")
        log("%s 缺项：%s" % (req_id, "、".join(missing)))
        return

    ref_paths = [resolve_ref_path(state, ref["source"]) for ref in req.get("refs", [])]
    if req.get("ref_noise"):
        try:
            ref_paths = [make_noisy_ref(p, int(req["ref_noise"])) for p in ref_paths]
        except Exception as exc:
            set_status(state, req_id, STATUS_FAILED, error="参考图加噪失败：%s" % exc)
            log("%s 参考图加噪失败：%s" % (req_id, exc))
            return
    log("%s 参考图顺序：%s" % (req_id, " | ".join(str(p) for p in ref_paths)))

    if dry_run:
        log("%s 预演通过，未提交；提示词 %d 字，尺寸 %s，种子 %s"
            % (req_id, len(req["prompt"]), req["size"], req["seed"]))
        return

    try:
        uploaded = [upload_reference(path) for path in ref_paths]
        workflow = build_workflow(req, uploaded)
        prompt_id = submit_prompt(workflow)
    except (error.URLError, OSError, ValueError, RuntimeError) as exc:
        set_status(state, req_id, STATUS_FAILED, error="%s: %s" % (type(exc).__name__, exc))
        log("%s 提交失败：%s" % (req_id, exc))
        return

    set_status(state, req_id, STATUS_QUEUED, job_id=prompt_id)
    log("%s 已入队：%s" % (req_id, prompt_id))


# ---------------------------------------------------------------------------
# 五、取回段
# ---------------------------------------------------------------------------


def wait_history(prompt_id: str) -> Dict[str, Any]:
    endpoint = CONFIG["comfy_url"] + "/history/" + prompt_id
    deadline = time.time() + CONFIG["job_timeout"]
    while time.time() < deadline:
        try:
            data = http_json("GET", endpoint)
        except (error.URLError, OSError):
            data = {}
        if prompt_id in data:
            return data[prompt_id]
        time.sleep(CONFIG["poll_interval"])
    raise TimeoutError("等待任务超时：%s" % prompt_id)


def first_output_image(history: Dict[str, Any]) -> Tuple[str, str, str]:
    outputs = history.get("outputs") or {}
    for node_output in outputs.values():
        for image in node_output.get("images", []):
            if image.get("type", "output") == "output":
                return image["filename"], image.get("subfolder", ""), image.get("type", "output")
    raise RuntimeError("任务完成但没有输出图片")


def download_image(filename: str, subfolder: str, image_type: str, target: Path) -> None:
    query = parse.urlencode({"filename": filename, "subfolder": subfolder, "type": image_type})
    url = CONFIG["comfy_url"] + "/view?" + query
    target.parent.mkdir(parents=True, exist_ok=True)
    with request.urlopen(url, timeout=CONFIG["request_timeout"]) as resp:
        target.write_bytes(resp.read())


def collect_one(req: Dict[str, Any], state: Dict[str, Any]) -> None:
    req_id = req["id"]
    entry = entry_for(state, req_id)
    if entry["status"] != STATUS_QUEUED or not entry.get("job_id"):
        return

    try:
        history = wait_history(entry["job_id"])
        filename, subfolder, image_type = first_output_image(history)
        version = int(entry.get("version", 0)) + 1
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        target = output_dir(req) / ("v%d_%s.png" % (version, stamp))
        download_image(filename, subfolder, image_type, target)
    except (error.URLError, OSError, RuntimeError, TimeoutError) as exc:
        set_status(state, req_id, STATUS_FAILED, error="%s: %s" % (type(exc).__name__, exc))
        log("%s 取回失败：%s" % (req_id, exc))
        return

    attempt = {
        "version": version,
        "file": str(target),
        "time": now_text(),
        "job_id": entry["job_id"],
        "status": STATUS_DONE,
        "size": req["size"],
        "seed": req["seed"],
        "model": "H3-Image",
        "refs": req.get("refs", []),
        "ref_noise": req.get("ref_noise"),
        "prompt": req["prompt"],
    }
    sidecar = target.with_suffix(".json")
    sidecar.write_text(json.dumps(attempt, ensure_ascii=False, indent=2), encoding="utf-8")

    attempts = entry.setdefault("attempts", [])
    attempts.append(attempt)
    set_status(state, req_id, STATUS_DONE, version=version, latest=str(target), job_id=None)
    log("%s 已出图：%s" % (req_id, target))


# ---------------------------------------------------------------------------
# 六、主流程与命令行
# ---------------------------------------------------------------------------


def select_requests(
    only: Optional[List[str]], include_all: bool
) -> List[Dict[str, Any]]:
    if only:
        return [find_request(req_id) for req_id in only]
    if include_all:
        return REQUESTS
    return []


def regenerate(req_ids: List[str], state: Dict[str, Any]) -> None:
    for req_id in req_ids:
        req = find_request(req_id)
        ok, missing = check_inputs(req, state)
        if not ok:
            log("%s 不能重出，仍缺：%s" % (req_id, "、".join(missing)))
            set_status(state, req_id, STATUS_WAITING, missing=missing)
            continue
        entry = entry_for(state, req_id)
        entry["regenerate_count"] = int(entry.get("regenerate_count", 0)) + 1
        set_status(state, req_id, STATUS_READY, reason="用户指定重出，旧结果保留")


def print_status(state: Dict[str, Any]) -> None:
    for req in all_requests():
        entry = state["requests"].get(req["id"], {})
        print("%-7s %-6s %s" % (req["id"], entry.get("status", "未登记"), req["title"]))


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="爽剧2 第01集场01 生图执行脚本")
    parser.add_argument("--comfy-url", default=None, help="ComfyUI 地址，默认读环境变量或 127.0.0.1:8190")
    parser.add_argument("--list", action="store_true", help="列出需求与当前状态")
    parser.add_argument("--check", action="store_true", help="只做资料检查，不提交")
    parser.add_argument("--only", nargs="+", help="只处理指定需求编号")
    parser.add_argument("--all", action="store_true", help="提交全部资料齐备的需求")
    parser.add_argument("--regenerate", nargs="+", help="指定重出的需求编号，设回待提交")
    parser.add_argument("--dry-run", action="store_true", help="预演：只检查与打印，不连服务")
    args = parser.parse_args(argv)

    if args.comfy_url:
        CONFIG["comfy_url"] = args.comfy_url.rstrip("/")

    state = load_state()

    if args.list:
        print_status(state)
        return 0

    if args.regenerate:
        regenerate(args.regenerate, state)
        if not (args.only or args.all):
            return 0

    if args.check:
        failed = False
        for req in all_requests():
            ok, missing = check_inputs(req, state)
            mark = "OK" if ok else "缺：" + "、".join(missing)
            print("%-7s %s" % (req["id"], mark))
            failed = failed or not ok
        return 1 if failed else 0

    selected = select_requests(args.only, args.all)
    if not selected:
        parser.error("请指定 --only 或 --all；本脚本不会默认提交任何需求")

    for req in selected:
        run_one(req, state, dry_run=args.dry_run)
    if not args.dry_run:
        for req in selected:
            collect_one(req, state)

    print_status(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
