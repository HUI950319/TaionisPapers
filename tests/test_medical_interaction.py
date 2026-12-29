"""Exercise the same excerpts at screening, PDF preview and reviewed-row audit."""

import pytest

from papermap import medical_results as results, medical_screening_cues as rules, seer_analysis as seer


def cue(text, title=""):
    return rules.cues(title, text, {}, filters={"interaction": ""})["interaction"]


def row(text, p="", **fields):
    return {"quote": text, "modifier": "Age", "interaction_p": p, "subgroup": "", "subgroup_p": "",
            "effect_p": "", **fields}


@pytest.mark.parametrize("text", [
    "The entity × age interaction was significant (P = 3.7 × 10-4)",
    "interaction testing (P = .005)",
    "interactions were not significant.",
    "sex-by-phosphate interaction.",
    "significant genotype-by-sex interactions",
    "No statistically significant interactions were detected.",
    "We tested for interactions.",
    "Effect modification by age (P = .005).",
    "P-values for interaction were .02 and .04.",
    "P for interactions = .02, .04.",
    "Interaction testing in people receiving immune therapy (P = .005).",
])
def test_statistical_mentions_precede_subgroups_but_plain_p_is_not_an_interaction_label(text):
    evidence = cue("Subgroup analyses. " + text)
    assert evidence.get("check") and evidence["check"] in text
    assert cue("", text) == evidence
    assert seer.interaction(row(text, subgroup="women")) == "check"
    candidate = row(text, ".005", effect_p=".005")
    results._ground_p(candidate)
    assert not candidate["interaction_p"] and not candidate["effect_p"]


@pytest.mark.parametrize("text", [
    "Molecular interactions were not significant.",
    "Significant interactions between immune cells and tumor cells.",
    "Tumor–immune interactions were significant.",
    "Protein-protein interaction testing (P = .01).",
    "Cell-cell interaction P = .03.",
    "Ligand-receptor interaction tests.",
    "Drug-drug interactions were significant.",
    "Intercellular interactions were significant.",
    "Tumor-stromal interactions were not significant.",
])
def test_biological_interactions_are_not_statistical_tests(text):
    assert cue(text) == {"missing": ""}
    assert seer.interaction(row(text)) == "missing"
    assert seer.interaction(row(text, subgroup="women")) == "subgroup"
    assert cue(text + " P-interaction = .07.") == {"formal": "P-interaction = .07"}


@pytest.mark.parametrize("label, p", [
    ("P-interaction", ".72"), ("P‑interaction", "< 0.05"), ("P-value for interaction", ".005"),
    ("Interaction p-value", "0.30"), ("交互作用检验 P 值", "0.21"),
    ("P for interaction", "1e-4"), ("P for interaction", "3.7 × 10-4"),
])
def test_unambiguous_labels_keep_original_spelling_and_exact_p(label, p):
    excerpt = f"{label} {p}" if p.startswith("<") else f"{label} = {p}"
    text = "Among women, HR 0.8, P = .02. " + excerpt + "."
    assert cue(text) == {"formal": excerpt}
    candidate = row(text, p, subgroup="women", subgroup_p=".02", effect_p=".02")
    results._ground_p(candidate)
    assert candidate["interaction_p"] == p and candidate["subgroup_p"] == ".02"
    assert not candidate["effect_p"] and seer.interaction(candidate) == "formal"


@pytest.mark.parametrize("text, p", [
    ("P for interaction <0.05 was considered significant.", "<0.05"),
    ("The prespecified threshold was P-interaction < .10.", "<.10"),
    ("P for interaction <0.05 was set as the significance threshold.", "<0.05"),
    ("We considered P for interaction <0.05 significant.", "<0.05"),
    ("P for interaction <0.05 indicated statistical significance.", "<0.05"),
    ("P for interaction = .05 and .07, respectively.", ".05"),
    ("P for interaction = .05. P-interaction = .05.", ".05"),
    ("P for interaction = .05. P-value for interaction not reported in women.", ".05"),
    ("P for interaction = .05e−", ".05"),
    ("P for interaction = 0.02 E", "0.02"),
    ("P for interaction = 1 × 10^", "1"),
    ("P for interaction = 0.02 × 10−", "0.02"),
    ("P for interaction = 1.2", "1"),
    ("Treatment by sex interaction and treatment by age interaction (P for interaction = .02).", ".02"),
])
def test_thresholds_incomplete_numbers_and_ambiguous_labels_require_review(text, p):
    assert cue(text).get("check")
    candidate = row(text, p)
    assert seer.interaction(candidate) == "check"
    results._ground_p(candidate)
    assert not candidate["interaction_p"]


@pytest.mark.parametrize("text", [
    "Age was recorded. The treatment by sex interaction was significant (P for interaction = 0.02).",
    "After adjusting for age, the treatment-by-sex interaction was significant (P-interaction = 0.02).",
    "The treatment × sex interaction (interaction P = 0.02).",
    "Interaction between treatment and sex (P-value for interaction = 0.02).",
    "Sex interaction (P for interaction = 0.02).",
    "The interaction with sex was significant (P for interaction = 0.02).",
    "In renal cell carcinoma the treatment by sex interaction was significant (P for interaction = 0.02).",
    "Interaction by sex, P for interaction = 0.02, 95% CI 0.8–0.9.",
])
def test_modifier_must_match_the_explicit_pair_even_if_mentioned_elsewhere(text):
    candidate = row(text, "0.02")
    assert seer.interaction(candidate) == "check"
    results._ground_p(candidate)
    assert not candidate["interaction_p"]
    correct = row(text, "0.02", modifier="Sex")
    results._ground_p(correct)
    assert correct["interaction_p"] == "0.02" and seer.interaction(correct) == "formal"


def test_do_not_borrow_a_mantissa_or_an_unlabelled_test_for_a_subgroup_or_main_effect():
    for text, value in (("P for interaction = 1 × 10-4.", "1"), ("P = .02e−", ".02"),
                        ("Interactions were significant (P = .02).", ".02")):
        candidate = row("Women. " + text, value, subgroup="Women", subgroup_p=value)
        results._ground_p(candidate)
        assert not candidate["interaction_p"] and not candidate["subgroup_p"]
        main = row(text, effect_p=value)
        results._ground_p(main)
        assert not main["effect_p"]
