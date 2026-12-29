"""One conversation with an MCP server over HTTP. The index board and the Kite MCP provider talk to their servers with it."""
import itertools
import json
import urllib.request

VERSION = "2025-06-18"


class Conversation:
    who = "The server"
    limit = 2_000_000                                        # bytes in one answer
    timeout = 12

    def __init__(self, url):
        self.url,self.session,self.count = url,None,itertools.count(1)
        self._post("initialize",{"protocolVersion":VERSION,"capabilities":{},"clientInfo":{"name":"mcp-client","version":"1.0"}})
        self._post("notifications/initialized",notify=True)

    def _headers(self):
        return {}

    def _open(self, request):
        return urllib.request.urlopen(request,timeout=self.timeout)

    def _post(self, method, params=None, notify=False):
        body = {"jsonrpc":"2.0","method":method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = next(self.count)
        headers = {"Content-Type":"application/json","Accept":"application/json, text/event-stream","User-Agent":"mcp-client/1.0",
                   "MCP-Protocol-Version":VERSION,**self._headers()}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        with self._open(urllib.request.Request(self.url,json.dumps(body).encode(),headers)) as response:
            raw = response.read(self.limit+1)
            self.session = response.headers.get("Mcp-Session-Id") or self.session
        if len(raw)>self.limit:
            raise ValueError(f"{self.who}'s answer is too large")
        if notify:
            return None
        text = raw.decode("utf-8")
        if not text.lstrip().startswith("{"):                # an event stream: the last event is the answer
            text = next((line[5:] for line in reversed(text.splitlines()) if line.startswith("data:")),"")
        reply = json.loads(text)
        if "result" not in reply:
            raise ValueError(f"{self.who} refused the request")
        return reply["result"]

    def tool(self, name, arguments):
        """The raw result of one tool."""
        return self._post("tools/call",{"name":name,"arguments":arguments})
