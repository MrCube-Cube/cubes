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
        blocks[f"{x},0,{z}"] = "#4CAF50"
        blocks[f"{x},-1,{z}"] = "#8D6E63"
        blocks[f"{x},-2,{z}"] = "#8D6E63"
        for y in range(-3, -7, -1):
            blocks[f"{x},{y},{z}"] = "#9E9E9E"

connected = set()
active_vehicles = set() # Координаты активных рулей-активаторов

DIRS = {"N": (0, 0, -1), "S": (0, 0, 1), "E": (1, 0, 0), "W": (-1, 0, 0)}

async def broadcast(message):
    if connected:
        data = json.dumps(message)
        await asyncio.gather(*(ws.send(data) for ws in connected), return_exceptions=True)

def get_connected_vehicle(start_key):
    visited = set()
    queue = [start_key]
    has_wheel = False
    while queue:
        curr = queue.pop(0)
        if curr in visited or curr not in blocks:
            continue
        col = blocks[curr].split(":")[0]
        if col not in ("#FF9800", "#76FF03", "#212121"):
            continue
        if col == "#212121":
            has_wheel = True
        visited.add(curr)
        if len(visited) > 40:
            break
        cx, cy, cz = map(int, curr.split(","))
        for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
            nk = f"{cx+dx},{cy+dy},{cz+dz}"
            if nk in blocks and nk not in visited:
                queue.append(nk)
    return visited if has_wheel else set()

async def engine_loop():
    while True:
        await asyncio.sleep(0.6)
        changes = []

        # 1. Работа поршней (толкают цепочку до 6 блоков в направлении стрелки)
        pistons = [(k, v) for k, v in list(blocks.items()) if v.startswith("#9C27B0")]
        for k, val in pistons:
            parts = val.split(":")
            d_code = parts[1] if len(parts) > 1 else "N"
            dx, dy, dz = DIRS.get(d_code, (0, 0, -1))
            px, py, pz = map(int, k.split(","))
            chain = []
            for step in range(1, 7):
                nk = f"{px + dx*step},{py},{pz + dz*step}"
                if nk in blocks:
                    if blocks[nk].startswith("#9C27B0"):
                        chain = []
                        break
                    chain.append((px + dx*step, py, pz + dz*step, blocks[nk]))
                else:
                    # Нашли пустое место — толкаем всю цепочку на 1 шаг вперёд
                    for bx, by, bz, bcol in reversed(chain):
                        blocks.pop(f"{bx},{by},{bz}", None)
                        blocks[f"{bx+dx},{by},{bz+dz}"] = bcol
                        changes.append({"x": bx, "y": by, "z": bz, "color": None})
                        changes.append({"x": bx+dx, "y": by, "z": bz+dz, "color": bcol})
                    break

        # 2. Работа машин (Руль-активатор + Слизь + Колёса)
        for v_key in list(active_vehicles):
            if v_key not in blocks or not blocks[v_key].startswith("#FF9800"):
                active_vehicles.discard(v_key)
                continue
            parts = blocks[v_key].split(":")
            d_code = parts[1] if len(parts) > 1 else "N"
            dx, dy, dz = DIRS.get(d_code, (0, 0, -1))
            veh_keys = get_connected_vehicle(v_key)
            if not veh_keys:
                continue

            # Проверяем, свободен ли путь впереди всей машины
            can_move = True
            for vk in veh_keys:
                vx, vy, vz = map(int, vk.split(","))
                if abs(vx + dx) > 48 or abs(vz + dz) > 48:
                    can_move = False
                    break
                nk = f"{vx+dx},{vy},{vz+dz}"
                if nk in blocks and nk not in veh_keys:
                    can_move = False
                    break

            if can_move:
                moved_data = {vk: blocks.pop(vk) for vk in veh_keys}
                for vk, bcol in moved_data.items():
                    vx, vy, vz = map(int, vk.split(","))
                    blocks[f"{vx+dx},{vy},{vz+dz}"] = bcol
                    changes.append({"x": vx, "y": vy, "z": vz, "color": None})
                    changes.append({"x": vx+dx, "y": vy, "z": vz+dz, "color": bcol})
                active_vehicles.discard(v_key)
                vx, vy, vz = map(int, v_key.split(","))
                active_vehicles.add(f"{vx+dx},{vy},{vz+dz}")
                # Подвозим игроков, стоящих на машине
                await broadcast({"type": "shift", "dx": dx, "dz": dz, "keys": list(veh_keys)})
            else:
                active_vehicles.discard(v_key)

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
                    active_vehicles.discard(key)
                else:
                    blocks[key] = msg["color"]
                await broadcast({"type": "block", "x": msg["x"], "y": msg["y"], "z": msg["z"], "color": msg["color"]})
            elif msg["type"] == "activate":
                key = f"{msg['x']},{msg['y']},{msg['z']}"
                if key in active_vehicles:
                    active_vehicles.discard(key)
                elif key in blocks and blocks[key].startswith("#FF9800"):
                    active_vehicles.add(key)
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
