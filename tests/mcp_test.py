import asyncio, json, sys
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters


async def main():
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["src/main.py"],
    )

    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # list tools
            tools = await session.list_tools()
            print("=" * 60)
            print("Available tools:")
            for t in tools.tools:
                print(f"  - {t.name}: {t.description}")
            print("=" * 60)

            # test fetch_latest_moment
            print("\n>>> fetch_latest_moment (no device_id)")
            result = await session.call_tool("fetch_latest_moment", {})
            text = result.content[0].text
            if result.isError:
                print(f"Error: {text}")
            else:
                data = json.loads(text)
                print(f"Latest moments count: {len(data)}")
                if data:
                    print(f"Newest createTime: {data[0].get('createTime')}")
                    print(f"Sample: {json.dumps(data[0], ensure_ascii=False)}")
            print("=" * 60)

            # test fetch_moment_by_timescope (last 24h)
            import time
            now = int(time.time() * 1000)
            yesterday = now - 86400000
            print(f"\n>>> fetch_moment_by_timescope ({yesterday} ~ {now})")
            result = await session.call_tool("fetch_moment_by_timescope", {
                "from": yesterday,
                "to": now,
            })
            text = result.content[0].text
            if result.isError:
                print(f"Error: {text}")
            else:
                data = json.loads(text)
                print(f"Total moments in last 24h: {len(data)}")
                for m in data:
                    print(f"  [{m.get('createTime')}] {json.dumps(m.get('content'), ensure_ascii=False)[:120]}")
            print("=" * 60)


if __name__ == "__main__":
    asyncio.run(main())
