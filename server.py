import asyncio
import json
import math
import os
import random
from http import HTTPStatus
import websockets
from websockets.http11 import Response
from websockets.datastructures import Headers

players = {}
blocks = {}
mobs = {}
fireballs = []

for x in range(-12, 13):
    for z in range(-12, 13):
        blocks[f"{x},0,{z}"] = "#4CAF50"
        blocks[f"{x},-1,{z}"] = "#8D6E63"
        blocks[f"{x},-2,{z}"] = "#8D6E63"
        for y in range(-3, -7, -1):
            blocks[f"{x},{y},{z}"] = "#9E9E9E"

connected = set()
vehicles = {}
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
        if col == "#212121":
            has_wheel = True
        visited.add(curr)
        if len(visited) > 45:
            break
        cx, cy, cz = map(int, curr.split(","))
        for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
            nk = f"{cx+dx},{cy+dy},{cz+dz}"
            if nk in blocks and nk not in visited:
                ncol = blocks[nk].split(":")[0]
                if col in ("#FF9800", "#76FF03") or ncol in ("#FF9800", "#76FF03", "#212121"):
                    queue.append(nk)
    return visited if has_wheel else set()
async def engine_loop():
    piston_timer = 0.0
    mob_net_timer = 0.0
    dt = 0.05
    while True:
        await asyncio.sleep(dt)
        piston_timer += dt
        mob_net_timer += dt

        for pid, v in list(vehicles.items()):
            if pid not in players or v["wheel"] not in blocks:
                vehicles.pop(pid, None)
                continue
            dx, dz = v["dx"], v["dz"]
            if dx == 0 and dz == 0:
                if v["prog"] != 0:
                    v["prog"] = 0
                    await broadcast({"type": "veh_sync", "keys": list(get_connected_vehicle(v["wheel"])), "ox": 0, "oz": 0})
                continue
            veh_keys = get_connected_vehicle(v["wheel"])
            if not veh_keys:
                vehicles.pop(pid, None)
                continue
            blocked = False
            for vk in veh_keys:
                vx, vy, vz = map(int, vk.split(","))
                if abs(vx + dx) > 48 or abs(vz + dz) > 48:
                    blocked = True
                    break
                nk = f"{vx+dx},{vy},{vz+dz}"
                if nk in blocks and nk not in veh_keys:
                    blocked = True
                    break
            if blocked:
                v["prog"] = 0
                await broadcast({"type": "veh_sync", "keys": list(veh_keys), "ox": 0, "oz": 0})
                continue
            v["prog"] += 3.2 * dt
            if v["prog"] >= 1.0:
                v["prog"] -= 1.0
                moved_data = {vk: blocks.pop(vk) for vk in veh_keys}
                new_keys = []
                for vk, bcol in moved_data.items():
                    vx, vy, vz = map(int, vk.split(","))
                    nk = f"{vx+dx},{vy},{vz+dz}"
                    blocks[nk] = bcol
                    new_keys.append(nk)
                wx, wy, wz = map(int, v["wheel"].split(","))
                v["wheel"] = f"{wx+dx},{wy},{wz+dz}"
                await broadcast({"type": "veh_step", "old": list(veh_keys), "new_blocks": {k: blocks[k] for k in new_keys}, "dx": dx, "dz": dz, "ox": dx * v["prog"], "oz": dz * v["prog"]})
            else:
                await broadcast({"type": "veh_sync", "keys": list(veh_keys), "ox": dx * v["prog"], "oz": dz * v["prog"]})
        if piston_timer >= 0.7:
            piston_timer = 0.0
            changes = []
            for k, val in [(k, v) for k, v in list(blocks.items()) if v.startswith("#9C27B0")]:
                parts = val.split(":")
                dx, dy, dz = DIRS.get(parts[1] if len(parts) > 1 else "N", (0, 0, -1))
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
                        for bx, by, bz, bcol in reversed(chain):
                            blocks.pop(f"{bx},{by},{bz}", None)
                            blocks[f"{bx+dx},{by},{bz+dz}"] = bcol
                            changes.append({"x": bx, "y": by, "z": bz, "color": None})
                            changes.append({"x": bx+dx, "y": by, "z": bz+dz, "color": bcol})
                        break
            for ch in changes:
                await broadcast({"type": "block", **ch})

        if mobs and players:
            for mid, m in list(mobs.items()):
                m["cd"] = max(0.0, m["cd"] - dt)
                nearest_pid, nearest_p, min_dist = None, None, 999.0
                for pid, p in players.items():
                    d = math.hypot(p["x"] - m["x"], p["z"] - m["z"])
                    if d < min_dist:
                        min_dist = d
                        nearest_pid = pid
                        nearest_p = p
                if not nearest_p:
                    continue

                if m["type"] == "blaze2":
                    m["y"] += (1.8 - m["y"]) * 2.0 * dt
                    if 4.5 < min_dist < 22:
                        ang = math.atan2(nearest_p["z"] - m["z"], nearest_p["x"] - m["x"])
                        m["x"] += math.cos(ang) * 1.8 * dt
                        m["z"] += math.sin(ang) * 1.8 * dt
                    if min_dist < 1.8 and m["cd"] <= 0:
                        m["cd"] = 1.5
                        await broadcast({"type": "hurt", "target": nearest_pid, "dmg": 15, "from_x": m["x"], "from_z": m["z"]})
                    elif min_dist < 16 and m["cd"] <= 0:
                        m["cd"] = 2.4
                        dx = nearest_p["x"] - m["x"]
                        dy = (nearest_p["y"] + 0.2) - m["y"]
                        dz = nearest_p["z"] - m["z"]
                        dist3 = max(0.1, math.sqrt(dx*dx + dy*dy + dz*dz))
                        fireballs.append({"x": m["x"], "y": m["y"], "z": m["z"], "vx": (dx/dist3)*8.5, "vy": (dy/dist3)*8.5, "vz": (dz/dist3)*8.5, "life": 3.0})

                elif m["type"] == "wolf":
                    if 1.2 < min_dist < 20:
                        ang = math.atan2(nearest_p["z"] - m["z"], nearest_p["x"] - m["x"])
                        nx = m["x"] + math.cos(ang) * 3.1 * dt
                        nz = m["z"] + math.sin(ang) * 3.1 * dt
                        m["y"] = 2.0 if f"{round(nx)},1,{round(nz)}" in blocks else 1.0
                        m["x"], m["z"] = nx, nz
                    if min_dist <= 1.4 and m["cd"] <= 0:
                        m["cd"] = 1.2
                        await broadcast({"type": "hurt", "target": nearest_pid, "dmg": 10, "from_x": m["x"], "from_z": m["z"]})
        for fb in list(fireballs):
            fb["x"] += fb["vx"] * dt
            fb["y"] += fb["vy"] * dt
            fb["z"] += fb["vz"] * dt
            fb["life"] -= dt
            hit = False
            for pid, p in players.items():
                if math.hypot(p["x"] - fb["x"], p["z"] - fb["z"]) < 0.8 and abs(p["y"] - fb["y"]) < 1.1:
                    await broadcast({"type": "hurt", "target": pid, "dmg": 12, "from_x": fb["x"], "from_z": fb["z"]})
                    hit = True
                    break
            bkey = f"{round(fb['x'])},{round(fb['y'])},{round(fb['z'])}"
            if hit or fb["life"] <= 0 or bkey in blocks:
                fireballs.remove(fb)

        if mob_net_timer >= 0.1 and (mobs or fireballs):
            mob_net_timer = 0.0
            await broadcast({"type": "mobs", "mobs": mobs, "fireballs": fireballs})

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
                players[player_id] = {"nick": (msg.get("nick") or "Куб")[:16], "c1": msg.get("c1", "#ff0055"), "c2": msg.get("c2", "#00ddff"), "x": 0, "y": 1.5, "z": 0, "hp": 100}
                await ws.send(json.dumps({"type": "init", "id": player_id, "blocks": blocks, "players": players, "mobs": mobs}))
                await broadcast({"type": "players", "players": players})
            elif msg["type"] == "color" and player_id in players:
                players[player_id]["c1"] = msg.get("c1", "#ff0055")
                players[player_id]["c2"] = msg.get("c2", "#00ddff")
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
            elif msg["type"] == "spawn_mob":
                if len(mobs) < 15:
                    mid = str(random.randint(10000, 99999))
                    mtype = msg.get("mob", "blaze2")
                    max_hp = 80 if mtype == "blaze2" else 30
                    mobs[mid] = {"type": mtype, "x": float(msg["x"]), "y": float(msg["y"]) + 0.5, "z": float(msg["z"]), "hp": max_hp, "max_hp": max_hp, "cd": 1.0}
                    await broadcast({"type": "mobs", "mobs": mobs, "fireballs": fireballs})
            elif msg["type"] == "hit":
                tid = msg.get("target")
                dmg = int(msg.get("dmg", 15))
                if tid in mobs:
                    mobs[tid]["hp"] -= dmg
                    if player_id in players:
                        px, pz = players[player_id]["x"], players[player_id]["z"]
                        ang = math.atan2(mobs[tid]["z"] - pz, mobs[tid]["x"] - px)
                        mobs[tid]["x"] += math.cos(ang) * 0.8
                        mobs[tid]["z"] += math.sin(ang) * 0.8
                    if mobs[tid]["hp"] <= 0:
                        mobs.pop(tid, None)
                    await broadcast({"type": "mobs", "mobs": mobs, "fireballs": fireballs})
                elif tid in players and player_id in players:
                    px, pz = players[player_id]["x"], players[player_id]["z"]
                    await broadcast({"type": "hurt", "target": tid, "dmg": dmg, "from_x": px, "from_z": pz})
            elif msg["type"] == "drive_toggle" and player_id in players:
                if player_id in vehicles:
                    v = vehicles.pop(player_id)
                    await broadcast({"type": "veh_sync", "keys": list(get_connected_vehicle(v["wheel"])), "ox": 0, "oz": 0})
                    await ws.send(json.dumps({"type": "driving", "active": False}))
                else:
                    key = f"{msg['x']},{msg['y']},{msg['z']}"
                    if key in blocks and blocks[key].startswith("#FF9800"):
                        if get_connected_vehicle(key):
                            vehicles[player_id] = {"wheel": key, "dx": 0, "dz": 0, "prog": 0.0}
                            await ws.send(json.dumps({"type": "driving", "active": True}))
                        else:
                            await ws.send(json.dumps({"type": "chat", "nick": "Система", "text": "Приклей к Рулю Колёса через Слизь!"}))
            elif msg["type"] == "drive_input" and player_id in vehicles:
                vehicles[player_id]["dx"] = max(-1, min(1, int(msg.get("dx", 0))))
                vehicles[player_id]["dz"] = max(-1, min(1, int(msg.get("dz", 0))))
            elif msg["type"] == "chat" and player_id in players:
                text = msg.get("text", "").strip()[:140]
                if text:
                    await broadcast({"type": "chat", "nick": players[player_id]["nick"], "text": text})
    finally:
        connected.remove(ws)
        vehicles.pop(player_id, None)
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
