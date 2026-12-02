from model import expand_powerpaint_task_tokens


def test_powerpaint_task_token_is_expanded_to_all_learned_embeddings():
    prompt = expand_powerpaint_task_tokens("P_obj a swimmer")
    assert "P_obj " not in prompt
    assert prompt.startswith("P_obj_0 P_obj_1")
    assert "P_obj_9 a swimmer" in prompt


def test_plain_prompt_is_unchanged():
    assert expand_powerpaint_task_tokens("a swimmer") == "a swimmer"
