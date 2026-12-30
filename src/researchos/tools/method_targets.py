"""Evidence of what a training example contains and what the model must produce."""

import re
import unicodedata

# A request for architecture, decoding settings or the effect on a metric is
# different from a request for a prediction target. Never trigger on "method",
# "decoder", or "training" alone.
_INPUT = r"\b(?:inputs?|tokens?|words?|sentences?|spans?|patches?|images?|documents?|text)\b"
_ACTION = r"\b(?:corrupt|nois|mask|perturb|delet|shuffl|remov|replac|permut)\w*\b"
_CH_INPUT = r"(?:输入|文本|图像|句子|词元)"
_CH_ACTION = r"(?:破坏|扰动|加噪|掩码|遮蔽|遮挡|删除|移除|打乱|替换)"
_ASK_INPUT = re.compile(
    rf"{_ACTION}.{{0,35}}{_INPUT}|{_INPUT}.{{0,35}}{_ACTION}"
    rf"|{_CH_INPUT}.{{0,14}}{_CH_ACTION}|{_CH_ACTION}.{{0,12}}{_CH_INPUT}"
)
_ASK_TARGET = re.compile(
    r"\b(?:(?:pre[ -]?)?training|denoising|reconstruction|prediction|self[ -]supervised|decoder)"
    r"[ -](?:objectives?|targets?|loss)\b"
    r"|\bwhat\b.{0,60}\b(?:predict|reconstruct|generate|recover)\w*\b"
    r"|\bdecoder\b.{0,35}\b(?:predict|generate|reconstruct)\w*\b"
    r"|(?:训练|去噪|重建|解码|预测|生成)(?:的)?(?:目标|任务|损失)"
    r"|(?:生成|预测|还原|重建|恢复)(?:的)?(?:什么|哪些|哪一|内容|对象)"
    r"|解码器.{0,14}(?:预测|重建|还原|恢复|生成)"
)
_MEASURE = re.compile(
    r"\b(?:accuracy|scores?|throughput|latency|ablations?|effects?|beam size|"
    r"batch size|learning rate|performance|benchmarks?|hyperparameters?)\b"
    r"|准确率|分数|消融|得分|性能|束宽|学习率|批量|超参数|影响"
)
_ATTENTION = re.compile(r"\b(?:attention|padding|causal) masks?\b|(?:注意力|填充|因果)掩码")
_EXCLUDED = re.compile(
    r"\b(?:related work|prior work|background|references|comparison|baselines?|"
    r"fine[ -]?tuning|downstream|experiments?|experimental|datasets?|results?|"
    r"evaluation|analysis|ablation|effect of|conclusions?|implementation details)\b"
    r"|相关工作|背景|参考文献|下游|微调|实验|结果|数据集|消融|对比|评测"
)
_TABLE = re.compile(
    r"(?:^|\n)\s*(?:table\s+|表\s*)[a-z\d]+[.:：\s]"
    r"|(?:\d+(?:\.\d+)?%?[ \t|]+){2}\d+(?:\.\d+)?%?\s*(?:\n|$)"
)
_INDIRECT = re.compile(
    r"\b(?:previous|prior|earlier|other|existing|recent)\s+(?:work|studies|methods?|models?)"
    r"|\bet al\.|\(\d{4}[a-z]?\)|\[\d+\]|相关研究|已有工作|此前研究|先前工作"
)
_BASELINE = re.compile(
    r"\b(?:our baseline|we (?:compare|replicate|reproduce)|their (?:model|method))\b"
    r"|对照组|复现了|基线模型"
)
_DOWNSTREAM = re.compile(
    r"\b(?:fine[ -]?tun\w*|at inference|at test time|beam search|downstream)\b"
    r"|微调|推理时|测试时|束搜索|下游"
)
_OWN = re.compile(r"\b(?:we|our)\b|我们|本文")
_NEGATIVE = re.compile(
    r"\b(?:not|never|without)\s+(?:predict|generat|reconstruct|recover)\w*"
    r"|(?:不|无需|未)(?:预测|生成|重建|恢复)"
)
_METHOD = re.compile(
    r"\b(?:methods?|model|approach|objectives?|pre[ -]?training|reconstruction|"
    r"generation|denoising)\b|方法|预训练|模型|目标|去噪"
)
_TRAINING = re.compile(
    r"\b(?:pre[ -]?train\w*|(?:is|are) trained|we train|training objective|"
    r"self[ -]?supervised|denoising|reconstruction loss)\b|预训练|训练目标|自监督|重建损失"
)
_UNIT = (
    r"\b(?:inputs?|sequences?|sentences?|documents?|text|tokens?|words?|spans?|"
    r"pixels?|patches?|images?|frames?|signals?|samples?|features?|regions?|audio)\b"
    r"|输入|文本|句子|图像|片段|词元|像素|信号|原文|原图"
)
# Compare distinct requested operations rather than counting mentions of a
# frequent term. Different grammatical forms and translations share a slot.
_OPERATIONS = (
    re.compile(r"\bmask(?:s|ed|ing)?\b|遮蔽|掩码|遮挡"),
    re.compile(r"\b(?:remov(?:e[ds]?|ing|al)|delet\w*|dropped|dropping)\b|删除|移除|丢弃"),
    re.compile(r"\b(?:shuffl\w*|permut\w*|reorder\w*)\b|打乱|重排|置换"),
    re.compile(r"\b(?:replac\w*|substitut\w*)\b|替换"),
    re.compile(r"\bin[ -]?fill\w*\b|填充|填空"),
    re.compile(r"\brotat\w*\b|旋转"),
    re.compile(r"\b(?:perturb\w*|noisy|added noise)\b|扰动|加噪"),
)
_CORRUPT = re.compile(r"\b(?:corrupt\w*|nois(?:ed|ing))\b|破坏|损坏")
_CONTENT = re.compile(_UNIT)
_TARGET = re.compile(
    r"\b(?:(?:predict|reconstruct|recover)(?:s|ing)?|(?:generat|restor)(?:es?|ing))\b"
    rf"[^.。]{{0,60}}(?:{_UNIT})"
    rf"|(?:{_UNIT}).{{0,70}}\b(?:generated|predicted|reconstructed|recovered|used as target)\b"
    r"|\b(?:likelihood of|output and|map(?:s|ping)? [^.]{1,55} to|target is)\s+(?:the )?"
    rf"(?:original|clean|unmasked)\s+(?:{_UNIT})"
    r"|\b(?:concatenat|combin|assembl|join)\w*\b[^.]{0,55}\binto\b[^.]{0,35}"
    r"\b(?:target|sequence|summary|output)\b"
    r"|(?:预测|生成|重建|恢复|还原).{0,20}(?:原文|原图|像素|句子|文本|片段|词元|输入|信号)"
)
_CONDITION = re.compile(
    r"\b(?:from|given|conditioned on|based on|using)\s+(?:the |an? )?"
    r"(?:remaining|rest of|visible|unmasked|corrupted|noisy|input|context)\b"
    r"|\b(?:reconstruction loss|negative log[ -]likelihood|cross[ -]entropy between)\b"
    r"|(?:根据|基于|利用|给定)(?:剩余|可见|未遮蔽|未掩码|加噪|损坏|输入)|重建损失|交叉熵"
)


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return re.sub(r"(?<=[a-z])-[ \t]*\r?\n(?=[a-z])", "", text)


def _request(goal: str) -> tuple[bool, bool, tuple[re.Pattern[str], ...]]:
    question = " ".join(_normalize(goal).split())
    inputs, targets = bool(_ASK_INPUT.search(question)), bool(_ASK_TARGET.search(question))
    if not (inputs or targets) or _MEASURE.search(question) or _ATTENTION.search(question):
        return False, False, ()
    return inputs, targets, tuple(op for op in _OPERATIONS if inputs and op.search(question))


def method_target_score(goal: str, text: str, section: str) -> tuple[int, ...]:
    """Prefer a local input–target relation over isolated objective terminology."""
    inputs, targets, requested = _request(goal)
    if not (inputs or targets):
        return ()
    heading = _normalize(section)
    if _EXCLUDED.search(heading):
        return ()
    normalized = _normalize(text)
    if _TABLE.search(normalized):
        return ()
    method = bool(_METHOD.search(heading))
    section_priority = int(method) + int(bool(_TRAINING.search(heading)))
    sentences = re.split(r"(?<!\bal\.)(?<=[.!?])\s+|(?<=。)", " ".join(normalized.split()))
    best: tuple[int, ...] = ()
    covered: set[re.Pattern[str]] = set()
    previous = ""
    attributed = False
    for sentence in sentences:
        if _BASELINE.search(sentence):
            attributed = True
        elif _OWN.search(sentence):
            attributed = False
        elif _INDIRECT.search(sentence):
            attributed = True
        if attributed or _DOWNSTREAM.search(sentence) or _NEGATIVE.search(sentence):
            previous = ""
            continue
        covered.update(op for op in requested if op.search(sentence))
        # Keep the relationship local even when a PDF window straddles two topics.
        pair = previous + " " + sentence
        previous = sentence
        changed = bool(
            _CONTENT.search(pair)
            and (_CORRUPT.search(pair) or any(op.search(pair) for op in _OPERATIONS))
        )
        target = bool(_TARGET.search(pair))
        if (inputs and not changed) or (targets and not target):
            continue
        if not (changed and target) and not (method and _TRAINING.search(heading + " " + pair)):
            continue
        best = max(
            best,
            (
                int(changed and target),
                int(target and bool(_CONDITION.search(pair))),
                section_priority,
                int(bool(_TRAINING.search(pair))),
                int(bool(re.search(r"\bdecoder\b|解码器", pair))),
                int(bool(_OWN.search(pair))),
            ),
        )
    if not best:
        return ()
    # One isolated operation should not displace a passage that explains
    # conditioning or the loss. Reward breadth only after the first operation.
    return best[0], max(0, len(covered) - 1), *best[1:3], len(covered), *best[3:]
