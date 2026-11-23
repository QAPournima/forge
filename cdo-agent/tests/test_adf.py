from cdo_agent.adf import md_to_adf


def _assert_no_empty_text(node):
    """Helper: walk the tree and assert no text nodes have empty text."""
    if node.get("type") == "text":
        assert node["text"] != ""
    for c in node.get("content", []):
        _assert_no_empty_text(c)


def test_headings_paragraphs_bullets_and_marks():
    doc = md_to_adf("# Bug finding details\nThe **real** id is `abc`.\n\n- one\n- see [MR](https://ci.example.com/x)\n")
    assert doc["type"] == "doc" and doc["version"] == 1
    h, p, ul = doc["content"]
    assert h == {"type": "heading", "attrs": {"level": 3}, "content": [{"type": "text", "text": "Bug finding details"}]}
    assert p["content"][1] == {"type": "text", "text": "real", "marks": [{"type": "strong"}]}
    assert p["content"][3] == {"type": "text", "text": "abc", "marks": [{"type": "code"}]}
    assert ul["type"] == "bulletList" and len(ul["content"]) == 2
    link = ul["content"][1]["content"][0]["content"][1]
    assert link["marks"] == [{"type": "link", "attrs": {"href": "https://ci.example.com/x"}}]


def test_code_block_keeps_lines_and_no_empty_text_nodes():
    doc = md_to_adf("Before\n```\nline 1\nline 2\n```\nAfter")
    assert doc["content"][1] == {"type": "codeBlock", "content": [{"type": "text", "text": "line 1\nline 2"}]}
    _assert_no_empty_text(doc)


def test_blank_only_code_block_has_no_empty_text():
    doc = md_to_adf("```\n\n```")
    assert doc["content"][0] == {"type": "codeBlock"}
    _assert_no_empty_text(doc)


def test_unclosed_fence_keeps_its_lines():
    doc = md_to_adf("Intro\n```\nx = 1")
    assert doc["content"][1] == {"type": "codeBlock", "content": [{"type": "text", "text": "x = 1"}]}
    _assert_no_empty_text(doc)


def test_empty_input_gives_one_empty_paragraph():
    doc1 = md_to_adf("")
    assert doc1 == {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}

    doc2 = md_to_adf("  \n")
    assert doc2 == {"type": "doc", "version": 1, "content": [{"type": "paragraph"}]}


def test_heading_levels_and_star_bullets():
    doc = md_to_adf("## A\n### B\n* c")
    assert doc["content"][0] == {"type": "heading", "attrs": {"level": 4}, "content": [{"type": "text", "text": "A"}]}
    assert doc["content"][1] == {"type": "heading", "attrs": {"level": 5}, "content": [{"type": "text", "text": "B"}]}
    assert doc["content"][2] == {"type": "bulletList", "content": [{"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "c"}]}]}]}
    _assert_no_empty_text(doc)
