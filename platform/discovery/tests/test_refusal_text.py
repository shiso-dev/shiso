"""The guided-create refusal the owner kept by hand (MOD2 part 2a, decision 0161 point 24)."""

from discovery.guided import CREATE_DENIED


def test_the_guided_create_refusal_keeps_its_combined_text() -> None:
    assert CREATE_DENIED == "Your role does not allow creating projects and environments."
