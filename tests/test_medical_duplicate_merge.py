"""A duplicate merge must not delete confirmable evidence or silently replace a decision."""
import pytest

from papermap import medical_extract, medical_triage
from .test_medical_brief import paper
from .test_medical_triage import lenses, make_choices, records, save  # noqa: F401


def test_paper_merge_preserves_extraction_and_undo(registry, lenses):
    old, new = paper(registry), paper(registry, doi="10.1010/another")
    a = lenses[0]
    batch = save(registry, a, make_choices([old]), source="library")
    registry.ensure_schema(medical_extract.SCHEMA)
    registry.execute("""INSERT INTO medical_extract_values
        (paper_id,template_id,template_version,field_id,field_json,value,source,revision,quote,exhibit,
         assisted_by,confirmed,updated_at) VALUES(?,'seer',1,'cohort','{}','study','pdf','abc','text','','',1,'now')""",
        (old,))
    registry.merge_duplicate_paper(old, new)
    assert records(registry, a, "library")[new]["decision"] == "include"
    assert registry.one("SELECT paper_id FROM medical_extract_values")[0] == new
    assert medical_triage.undo(registry, a, batch)["updated"] == 1
    assert records(registry, a, "library")[new]["decision"] == "pending"
    assert registry.query("PRAGMA foreign_key_check") == []


def test_conflict_retained_until_reviewed(registry, lenses):
    old, new = paper(registry), paper(registry, doi="10.1010/another")
    a = lenses[0]
    save(registry, a, make_choices([old]), source="library")
    batch = save(registry, a, make_choices([new], "exclude"), source="library")
    before = records(registry, a, "library")
    with pytest.raises(ValueError, match="速筛"):
        registry.merge_duplicate_paper(old, new)
    assert before == records(registry, a, "library")
    medical_triage.undo(registry, a, batch)
    registry.merge_duplicate_paper(old, new)
    assert records(registry, a, "library")[new]["decision"] == "include"
