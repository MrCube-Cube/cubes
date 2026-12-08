import asyncio
import json
import os
from http import HTTPStatus
import websockets
from websockets.http11 import Response
from websockets.datastructures import Headers

players = {}
blocks = {}

# Генерируем платформу 25x25: 1 слой травы, 2 слоя земли, 4 слоя камня
for x in range(-12, 13):
    for z in range(-12, 13):
        blocks[f"{x},0,{z}"] = "#4CAF50"   # 1 слой травы
        blocks[f"{x},-1,{z}"] = "#8D6E63"  # Земля (слой 1)
        blocks[f"{x},-2,{z}"] = "#8D6E63"  # Земля (слой 2)
        for y in range(-3, -7, -1):        # 4 слоя камня (-3, -4, -5, -6)
            blocks[f"{x},{y},{z}"] = "#9E9E9E"

connected = set()

async def broadcast(message):
    if connected:
        data = json.dumps(message)
        await asyncio.gather(*(ws.send(data) for ws in connected), return_exceptions=True)

async def engine_loop():
    step = 0
    while True:
        await asyncio.sleep(0.8)
        direction = 1 if (step % 4) < 2 else -1
        step += 1
        motors = [k for k, color in blocks.items() if color.startswith("#9C27B0")]
        if not motors:
            continue
        changes = []
        for m in motors:
            mx, my, mz = map(int, m.split(","))
            target_key = f"{mx + direction},{my},{mz}"
            next_key = f"{mx + direction * 2},{my},{mz}"
            if target_key in blocks and not blocks[target_key].startswith("#9C27B0") and next_key not in blocks:
                moved_color = blocks.pop(target_key)
                blocks[next_key] = moved_color
                changes.append({"x": mx + direction, "y": my, "z": mz, "color": None})
                changes.append({"x": mx + direction * 2, "y": my, "z": mz, "color": moved_color})
        for ch in changes:
            await broadcast({"type": "block", **ch})

def process_request(connection, request):
    if request.headers.get("Upgrade", "").lower() != "websocket":
        with open("index.html", "rb") as f:
            body = f.read()
        headers = Headers([("Content-Type", "text/html; charset=utf-8")])
        return Response(HTTPStatus.OK.value, "OK", headers, body)

async def handler(ws):
    connected.add(ws)
    player_id = str(id(ws))
    try:
        async for raw_msg in ws:
            msg = json.loads(raw_msg)
            if msg["type"] == "join":
                players[player_id] = {
                    "nick": (msg.get("nick") or "Куб")[:16],
                    "c1": msg.get("c1", "#ff0055"),
                    "c2": msg.get("c2", "#00ddff"),
                    "x": 0, "y": 1.5, "z": 0
                }
                await ws.send(json.dumps({"type": "init", "id": player_id, "blocks": blocks, "players": players}))
                await broadcast({"type": "players", "players": players})
            elif msg["type"] == "move" and player_id in players:
                players[player_id].update({"x": msg["x"], "y": msg["y"], "z": msg["z"]})
                await broadcast({"type": "players", "players": players})
            elif msg["type"] == "block":
                if abs(msg["x"]) > 50 or abs(msg["y"]) > 50 or abs(msg["z"]) > 50:
                    continue
                key = f"{msg['x']},{msg['y']},{msg['z']}"
                if msg["color"] is None:
                    blocks.pop(key, None)
                else:
                    blocks[key] = msg["color"]
                await broadcast({"type": "block", "x": msg["x"], "y": msg["y"], "z": msg["z"], "color": msg["color"]})
            elif msg["type"] == "chat" and player_id in players:
                text = msg.get("text", "").strip()[:140]
                if text:
                    await broadcast({"type": "chat", "nick": players[player_id]["nick"], "text": text})
    finally:
        connected.remove(ws)
        players.pop(player_id, None)
        await broadcast({"type": "players", "players": players})

async def main():
    port = int(os.environ.get("PORT", 8765))
    print(f"Сервер запущен на порту {port}")
    asyncio.create_task(engine_loop())
    async with websockets.serve(handler, "0.0.0.0", port, process_request=process_request):
        await asyncio.Future()

if __name__ == "__main__":
    asyncio.run(main())
