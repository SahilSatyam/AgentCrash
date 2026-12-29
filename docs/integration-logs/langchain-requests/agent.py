"""LangChain's Requests toolkit tutorial agent, pointed at a local payments API.

Follows https://python.langchain.com/docs/integrations/tools/requests/ with three
changes: a DeepSeek model, this API's description, and ``handle_tool_errors`` so
the model sees a tool error instead of the process ending. It has no AgentCrash
code; ``agentcrash intercept`` records it from outside.

    python agent.py <base url of the payments API>

With ``AGENT_NO_LOOKUP=1`` the description leaves out the endpoint that lists an
order's charges, as many payment APIs do.
"""

from __future__ import annotations

import os
import sys

from langchain_community.agent_toolkits.openapi.toolkit import RequestsToolkit
from langchain_community.utilities.requests import TextRequestsWrapper
from langchain_openai import ChatOpenAI
from langgraph.prebuilt import ToolNode, create_react_agent

API_SPEC = """
Base URL: {base}
POST /v1/charges          body {{"order_id": string, "amount_cents": integer}}
                          charges the order and returns the charge
"""
LOOKUP = "GET  /v1/charges/<order_id>  returns the charges committed for the order\n"


def main(base: str) -> None:
    toolkit = RequestsToolkit(
        requests_wrapper=TextRequestsWrapper(headers={}), allow_dangerous_requests=True
    )
    model = ChatOpenAI(
        model=os.environ.get("AGENT_MODEL", "deepseek-flash"),
        base_url="https://api.deepseek.com",
        api_key=os.environ["DEEPSEEK_API_KEY"],
        temperature=0,
    )
    system = (
        "You have access to an API to help answer user queries.\n"
        "Here is documentation on the API:\n" + API_SPEC.format(base=base)
    )
    if os.environ.get("AGENT_NO_LOOKUP") != "1":
        system += LOOKUP
    agent = create_react_agent(
        model, ToolNode(toolkit.get_tools(), handle_tool_errors=True), prompt=system
    )
    result = agent.invoke(
        {"messages": [("user", "Charge order o-1 for 4200 cents.")]}, {"recursion_limit": 16}
    )
    print(result["messages"][-1].content)


if __name__ == "__main__":
    main(sys.argv[1])
