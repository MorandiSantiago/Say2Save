"""Read-only MCP check for a synthetic meeting in a local Windows pilot."""

import argparse
import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def verify(port: int, meeting_id: int, phrase: str, speaker: str) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-I", "-m", "local_meeting_ai.mcp.server"],
        env={
            "M2N_MCP_BASE_URL": f"http://127.0.0.1:{port}",
            "TEMP": os.environ["TEMP"],
            "TMP": os.environ["TMP"],
        },
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as client:
        await client.initialize()

        async def call(name, **kwargs):
            result = await client.call_tool(name, kwargs)
            if result.is_error or not result.structured_content:
                raise RuntimeError(f"MCP failed for {name}")
            return result.structured_content

        status = await call("meet2notes_status")
        if not status["connected"]:
            raise RuntimeError("MCP disconnected")
        detail = await call("get_meeting", meeting_id=meeting_id)
        if detail["meeting"]["id"] != meeting_id:
            raise RuntimeError("Unexpected meeting")
        page = await call("get_transcript", meeting_id=meeting_id, segment_limit=200)
        segments = page["segments"]
        if not any(s["speaker"] == speaker for s in segments):
            raise RuntimeError("Expected speaker missing in transcript")
        search = await call("find_in_transcripts", meeting_id=meeting_id, query=phrase)
        if not any(r["meeting_id"] == meeting_id for r in search["results"]):
            raise RuntimeError("Expected search result missing")
        print("MCP OK", len(segments), "segments,", len(search["results"]), "matches")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("meeting_id", type=int)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--phrase", default="parque")
    parser.add_argument("--speaker", default="Carlos")
    args = parser.parse_args()
    asyncio.run(verify(args.port, args.meeting_id, args.phrase, args.speaker))
