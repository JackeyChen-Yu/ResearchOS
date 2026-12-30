"""Synthetic selection checks. No named model, article or fixed page is required."""

import pytest

from researchos.tools.method_targets import method_target_score

QUESTION = "How are input patches masked or shuffled, and what does the decoder predict?"
DEFINITION = (
    "We mask image patches. The decoder reconstructs the original pixels from the visible patches."
)


def test_requested_transformations_are_counted_once_and_in_the_goal_language():
    multiple = "We permute and mask image patches. The network reconstructs the original pixels."
    repeated = "We mask the masked patches before masking. The decoder predicts the masked pixels."
    one = "We mask image patches. The decoder predicts the missing pixels."
    score = method_target_score(QUESTION, multiple, "Abstract")
    assert score > method_target_score(QUESTION, DEFINITION, "Pre-training")
    assert method_target_score(QUESTION, one, "Method") == method_target_score(
        QUESTION, repeated, "Method"
    )
    # An unrequested operation cannot displace an explicit decoding condition.
    targeted = "输入图像如何遮挡，解码器预测什么？"
    assert method_target_score(targeted, DEFINITION, "Method") > method_target_score(
        targeted, multiple, "Method"
    )


def test_conditional_generation_and_loss_have_priority_over_a_mention():
    summary = "We corrupt audio and recover the clean signal."
    conditional = (
        "We remove frames from audio. The masked frames are generated from the rest of the signal."
    )
    loss = (
        "We corrupt audio and minimize reconstruction loss between the output and the clean signal."
    )
    goal = "Describe input corruption and the pre-training target."
    mention = method_target_score(goal, summary, "Abstract")
    assert method_target_score(goal, conditional, "Abstract") > mention
    assert method_target_score(goal, loss, "2.1 Model") > mention > ()
    assert method_target_score(goal, summary, "Pretraining") > mention


@pytest.mark.parametrize(
    ("goal", "text", "section"),
    [
        ("自监督训练目标是什么？", "预训练时我们遮蔽部分图像，基于可见片段重建原图。", "模型"),
        (
            "What is the prediction target?",
            "We train the network to predict the next token.",
            "Method",
        ),
        ("What is masked in the input?", "During pre-training we mask audio frames.", "Model"),
        ("How are input tokens removed?", "We delete tokens.", "Pre-training"),
        ("What does the decoder predict?", "It predicts the next token.", "Pre-training"),
        (
            "Which inputs are removed and what is generated?",
            "We delete words and concatenate those words into a target sequence.",
            "Training Objectives",
        ),
        (
            "How are inputs corrupted? Explain the decoder target.",
            "We corrupt the input. The decoder recon-\nstructs the original se-\nquence.",
            "1.2 Approach",
        ),
    ],
)
def test_other_modalities_line_wraps_and_single_facet_questions(goal, text, section):
    assert method_target_score(goal, text, section)


@pytest.mark.parametrize(
    "goal",
    [
        "How does the attention layer implement sparse routing?",
        "Compare downstream accuracy after pre-training.",
        "What is the effect of the pre-training objective on accuracy?",
        "Find the masked input ablation scores.",
        "How does a causal mask affect input attention?",
        "How does masking tokens change prediction loss and performance?",
        "如何设计输入的注意力掩码？",
        "模型解码器采用何种注意力机制？",
        "比较两种方法的解码束宽和生成性能。",
        "预训练目标对性能的影响如何？",
    ],
)
def test_unrelated_tasks_never_reserve_a_training_slot(goal):
    assert method_target_score(goal, DEFINITION, "Pre-training") == ()


@pytest.mark.parametrize(
    ("text", "section"),
    [
        (DEFINITION, "2 Related Work"),
        (DEFINITION, "5 Downstream Tasks"),
        (DEFINITION, "4 Experimental Setup"),
        (DEFINITION, "Ablation results"),
        ("Table 4: " + DEFINITION, "Method"),
        ("Method   19.2  12.6  11.3\n" + DEFINITION, "Model"),
        ("Prior work masks image patches and reconstructs the missing pixels.", "Method"),
        ("Our baseline masks image patches and predicts the missing pixels.", "Method"),
        ("We mask input patches.", "Pre-training"),
        ("We predict the next token.", "Pre-training"),
        ("Earlier et al. (2020) mask patches. Their model predicts the missing pixels.", ""),
        ("During fine-tuning we mask patches and predict masked pixels.", "Architecture"),
        ("We mask input patches but do not predict the missing pixels.", "Approach"),
        ("Our decoder generates outputs with beam search.", "Model"),
        ("The encoder receives inputs. The decoder has six blocks.", "Method"),
        ("Masking patches is optional. Hardware is described below. We predict tokens.", ""),
    ],
)
def test_tables_attribution_and_unlinked_mentions_do_not_define_the_target(text, section):
    assert method_target_score(QUESTION, text, section) == ()


def test_authors_can_introduce_their_own_objective_after_a_citation():
    previous = "Earlier et al. (2018) removed inputs and predicted hidden words."
    assert not method_target_score(QUESTION, previous, "Introduction")
    assert method_target_score(QUESTION, previous + " " + DEFINITION, "Introduction")
