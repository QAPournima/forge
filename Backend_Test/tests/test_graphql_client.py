from unittest.mock import MagicMock, patch

import pytest

from lib.graphql_client import GraphqlError, execute


@patch("lib.graphql_client.requests.post")
def test_execute_returns_data_on_success(mock_post):
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": {"createTemplate": {"__typename": "CreateTemplateOutput", "ID": 1}}}
    mock_post.return_value = mock_response

    result = execute(
        "mutation { createTemplate { ID } }",
        {},
        id_token="token-123",
        graphql_endpoint="https://graphql.example",
    )

    assert result == {"createTemplate": {"__typename": "CreateTemplateOutput", "ID": 1}}
    mock_post.assert_called_once_with(
        "https://graphql.example",
        json={"query": "mutation { createTemplate { ID } }", "variables": {}},
        headers={"Authorization": "token-123"},
        timeout=15,
    )


@patch("lib.graphql_client.requests.post")
def test_execute_raises_graphql_error_when_errors_present(mock_post):
    mock_response = MagicMock()
    mock_response.json.return_value = {"data": None, "errors": [{"message": "Field 'X' is undefined"}]}
    mock_post.return_value = mock_response

    with pytest.raises(GraphqlError, match="Field 'X' is undefined"):
        execute("query { x }", {}, id_token="token-123", graphql_endpoint="https://graphql.example")
