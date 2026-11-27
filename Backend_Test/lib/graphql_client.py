"""Executes GraphQL queries/mutations against the staging internal-api
endpoint using an already-obtained Cognito id-token (see storefront_login.py
for how to get one). Kept separate from storefront_login.py so this module
has no Playwright dependency -- everything here is a plain HTTP call.
"""

import os

import requests


class GraphqlError(Exception):
    """Raised when a GraphQL response contains errors."""


def execute(query, variables, id_token, graphql_endpoint=None):
    graphql_endpoint = graphql_endpoint or os.environ["STAGING_GRAPHQL_ENDPOINT"]

    response = requests.post(
        graphql_endpoint,
        json={"query": query, "variables": variables},
        headers={"Authorization": id_token},
        timeout=15,
    )
    response.raise_for_status()
    body = response.json()
    errors = body.get("errors")
    if errors:
        raise GraphqlError("; ".join(e.get("message", "") for e in errors))
    return body.get("data")
