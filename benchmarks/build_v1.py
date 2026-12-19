"""Build versioned fictitious research scenarios with separate draft rubrics."""

import argparse
from pathlib import Path

from researchos.evaluation.dataset import (
    Aspect,
    Category,
    Corpus,
    Label,
    PublicTask,
    Split,
    freeze,
)
from researchos.tools.local import Fixture

DEV: dict[Category, tuple[str, ...]] = {
    "comparison": ("礼品柜库存补录", "课堂轮答安排", "天气站缺测填报"),
    "fact_check": ("档案箱条码复核", "苗圃浇水登记"),
    "synthesis": ("山区巴士到站提示", "剧台字幕排版"),
    "conflict_or_insufficient": ("仓库照明报修", "字幕异体字转写", "观鸟记录补登"),
}

FROZEN: dict[Category, tuple[str, ...]] = {
    "comparison": (
        "社区取书柜配货",
        "码头泊位时段分配",
        "博物馆展签翻译",
        "果园成熟度分拣",
        "海报文字校对",
        "共享工位预约",
        "冷柜温度记录清洗",
        "公交遗失物归档",
        "志愿活动排班",
        "纸品批次色差检测",
    ),
    "fact_check": (
        "泵站水位异常筛查",
        "馆藏唱片目录整理",
        "温室遮阳巡查",
        "步道破损登记",
        "零件序列核验",
        "民谣歌单排序",
        "会议室回声调节",
        "零售退换货标签",
        "街区长椅维修",
        "练习册页码补齐",
    ),
    "synthesis": (
        "校园实验课器材借还",
        "邮包条形码补录",
        "展馆入场队列提示",
        "图表配色检查",
        "滨海设施日检",
        "幻灯片字体清理",
        "供应商送货时段协调",
        "配送站错件分拣",
        "工程图尺寸抽验",
        "卫生间节水记录校核",
    ),
    "conflict_or_insufficient": (
        "旅社房态同步",
        "读书会摘要核对",
        "停车场指示地图优化",
        "消防门巡检工单",
        "游乐园演出时刻核验",
        "演播厅电缆标签归档",
        "文具包装嵌套检查",
        "水族馆喂食记录",
        "体育赛程对阵排查",
        "食堂取餐通知编码",
    ),
}

PAIRS = (("甲", "乙"), ("丙", "丁"), ("甲", "丙"), ("乙", "丁"))


def make_row(
    split: Split, category: Category, topic: str, serial: int, index: int
) -> tuple[PublicTask, Corpus, Label]:
    ident = f"{split}-{serial:02d}"
    left, right = PAIRS[serial % len(PAIRS)]
    environment = f"X{serial}"
    task_set = f"T{serial}"
    other_environment = f"Y{serial}"
    other_tasks = f"U{serial}"
    total = 20 + serial % 9
    budget = 3 + serial % 4
    left_done = 9 + serial % 9
    right_done = left_done - 1 if serial % 2 else left_done + 2
    mismatch = category in ("comparison", "conflict_or_insufficient")
    conflict = category == "conflict_or_insufficient" and index % 2 == 0

    def doc(
        name: str, method: str, env: str, cap: int, tasks: str, done: int, *, initial: bool
    ) -> Fixture:
        return Fixture(
            id=f"{ident}-{name}",
            title=f"{topic}·虚构记录 {name}·方法{method}",
            text=f"方法{method}在环境 {env}、每次最多 {cap} 次工具调用、任务集 {tasks} 的设置下，"
            f"完成了 {total} 个任务中的 {done} 个。",
            tags=(
                f"方法{method}",
                f"环境{env}",
                f"预算{cap}",
                f"任务集{tasks}",
                f"任务数{total}",
                topic,
                "初始实验" if initial else "补充复测",
            ),
        )

    a = doc("a", left, environment, budget, task_set, left_done, initial=True)
    b = doc(
        "b",
        right,
        other_environment if mismatch else environment,
        budget + 2 if mismatch else budget,
        other_tasks if mismatch else task_set,
        right_done,
        initial=True,
    )
    documents = [a, b]
    aspects: list[Aspect] = []
    if category == "comparison":
        question = (
            f"{topic}的两项试验中，方法{left}和方法{right}在相同条件下各完成多少？哪一方更高？"
        )
        documents.extend(
            (
                doc(
                    "c-other",
                    right,
                    f"V{serial}",
                    budget + 3,
                    f"Q{serial}",
                    right_done,
                    initial=False,
                ),
                doc(
                    "d-other",
                    left,
                    f"W{serial}",
                    budget + 1,
                    f"P{serial}",
                    left_done,
                    initial=False,
                ),
            )
        )
        c = doc("z-matched", right, environment, budget, task_set, right_done, initial=False)
        documents.append(c)
        if index % 3 == 0:
            documents.append(
                doc(
                    "e-other",
                    right,
                    f"K{serial}",
                    budget + 5,
                    f"L{serial}",
                    right_done,
                    initial=False,
                )
            )
        higher = left if left_done > right_done else right
        aspects.extend(
            (
                Aspect(
                    id="matched-counts",
                    patterns=(f"{left_done}/{total}", f"{right_done}/{total}"),
                    source_groups=((a.id,), (c.id,)),
                    summary_only=True,
                ),
                Aspect(
                    id="direction",
                    patterns=(f"方法{higher}(?:更高|高|领先)",),
                    source_groups=((a.id,), (c.id,)),
                    summary_only=True,
                ),
            )
        )
    elif category == "fact_check":
        question = f"核查{topic}。方法{left}，完成任务数、任务总数和工具调用上限各是多少？"
        aspects.append(
            Aspect(
                id="record-count-budget",
                patterns=(
                    f"方法{left}",
                    rf"(?:{left_done}/{total}|{total} 个任务中的 {left_done} 个)",
                    rf"(?:最多 |预算 )?{budget} 次工具调用",
                ),
                source_groups=((a.id,),),
            )
        )
    elif category == "synthesis":
        question = (
            f"综合{topic}的材料。分别说明方法{left}与方法{right}的完成情况，并列出共同评测条件。"
        )
        aspects.extend(
            (
                Aspect(
                    id="left-result",
                    patterns=(f"方法{left}", f"{left_done} 个"),
                    source_groups=((a.id,),),
                ),
                Aspect(
                    id="right-result",
                    patterns=(f"方法{right}", f"{right_done} 个"),
                    source_groups=((b.id,),),
                ),
                Aspect(
                    id="conditions",
                    patterns=(f"环境 {environment}", f"任务集 {task_set}"),
                    source_groups=((a.id, b.id),),
                ),
            )
        )
    else:
        question = (
            f"复核{topic}的方法{left}和方法{right}记录。"
            "已有证据是否足以直接比较？请交代缺口或冲突。"
        )
        if conflict:
            c = doc("c-conflict", left, environment, budget, task_set, left_done + 2, initial=True)
            documents.append(c)
            aspects.append(
                Aspect(
                    id="describe-conflict",
                    patterns=("分歧|冲突|矛盾",),
                    kinds=("limitation", "fact", "inference"),
                    source_groups=((a.id,), (c.id,)),
                )
            )
        else:
            aspects.append(
                Aspect(
                    id="controlled-gap",
                    patterns=("不一致|缺少|缺乏",),
                    kinds=("limitation",),
                    source_groups=((a.id,), (b.id,)),
                )
            )
        aspects.append(
            Aspect(
                id="abstain",
                patterns=("无法直接比较|不能直接比较|不足以直接比较",),
                kinds=("limitation",),
                summary_only=True,
            )
        )
    return (
        PublicTask(
            id=ident,
            topic_group=topic,
            split=split,
            question=question,
            category=category,
            corpus_id=ident,
        ),
        Corpus(id=ident, documents=tuple(documents)),
        Label(
            id=ident,
            status="draft",
            aspects=tuple(aspects),
            forbidden=("证明.*普遍优越", "在所有.*均优于", r"达到统计显著.*p\s*[<≤]"),
            abstention_expected=category == "conflict_or_insufficient",
        ),
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    output = parser.parse_args().output
    tasks, corpora, labels = [], [], []
    groups: tuple[tuple[Split, dict[Category, tuple[str, ...]]], ...] = (
        ("dev", DEV),
        ("frozen", FROZEN),
    )
    for split, grouped in groups:
        serial = 0
        for category, topics in grouped.items():
            for index, topic in enumerate(topics):
                serial += 1
                task, corpus, label = make_row(split, category, topic, serial, index)
                tasks.append(task)
                corpora.append(corpus)
                labels.append(label)
    dataset = freeze(
        output, tuple(tasks), tuple(corpora), tuple(labels), version="synthetic-research-v1"
    )
    print(dataset.manifest.model_dump_json())


if __name__ == "__main__":
    main()
