import asyncio
import json
import math
import os
import random
from http import HTTPStatus
import websockets
from websockets.http11 import Response
from websockets.datastructures import Headers

SAVE_FILE = "world_save.json"
players = {}
blocks = {}
mobs = {}
fireballs = []

def generate_default_world():
    w = {}
    for x in range(-12, 13):
        for z in range(-12, 13):
            w[f"{x},0,{z}"] = "#4CAF50"
            w[f"{x},-1,{z}"] = "#8D6E63"
            w[f"{x},-2,{z}"] = "#8D6E63"
            for y in range(-3, -7, -1):
                w[f"{x},{y},{z}"] = "#9E9E9E"
    return w

if os.path.exists(SAVE_FILE):
    try:
        with open(SAVE_FILE, "r", encoding="utf-8") as f:
            blocks = json.load(f)
    except Exception:
        blocks = generate_default_world()
else:
    blocks = generate_default_world()

connected = set()
vehicles = {}   # pid -> {wheel, dx, dy, dz, yaw, prog, is_rot}
elevators = {}  # key -> {dir: 1/-1, moved: 0}
bearings = {}   # key -> {angle: 0.0}
magnets = {}    # key -> mode ("pull" / "push")

DIRS = {
    "N": (0, 0, -1), "S": (0, 0, 1),
    "E": (1, 0, 0),  "W": (-1, 0, 0),
    "U": (0, 1, 0),  "D": (0, -1, 0)
}
async def broadcast(message):
    if connected:
        data = json.dumps(message)
        await asyncio.gather(*(ws.send(data) for ws in connected), return_exceptions=True)

# Строгая склейка ТОЛЬКО через Слизь (#76FF03) и управляющий блок
def get_slime_structure(start_key, require_wheel=False):
    visited = set()
    queue = [start_key]
    has_wheel = False
    has_balloon = False
    drills = []

    while queue:
        curr = queue.pop(0)
        if curr in visited or curr not in blocks:
            continue
        col = blocks[curr].split(":")[0]
        if col == "#212121":
            has_wheel = True
        if col == "#E91E63": # Воздушный шар / Двигатель вверх
            has_balloon = True
        if col == "#00BCD4": # Бур / Дрель
            drills.append(curr)

        visited.add(curr)
        if len(visited) > 65:
            break

        cx, cy, cz = map(int, curr.split(","))
        # Слизь (#76FF03) и управляющие блоки передают склейку соседям; обычные блоки просто прилипают к слизи
        is_glue = (curr == start_key) or (col == "#76FF03")
        if is_glue:
            for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
                nk = f"{cx+dx},{cy+dy},{cz+dz}"
                if nk in blocks and nk not in visited:
                    queue.append(nk)

    if require_wheel and not (has_wheel or has_balloon):
        return set(), False, []
    return visited, has_balloon, drills
async def engine_loop():
    piston_timer = 0.0
    mob_net_timer = 0.0
    save_timer = 0.0
    dt = 0.05

    while True:
        await asyncio.sleep(dt)
        piston_timer += dt
        mob_net_timer += dt
        save_timer += dt

        if save_timer >= 15.0:
            save_timer = 0.0
            try:
                with open(SAVE_FILE, "w", encoding="utf-8") as f:
                    json.dump(blocks, f)
            except Exception:
                pass

        # 1. Плавное движение машин и дирижаблей (Руль 1 и Руль 2.0)
        for pid, v in list(vehicles.items()):
            if pid not in players or v["wheel"] not in blocks:
                vehicles.pop(pid, None)
                continue
            dx, dy, dz = v["dx"], v["dy"], v["dz"]
            struct, has_balloon, drills = get_slime_structure(v["wheel"], require_wheel=True)
            if not struct:
                vehicles.pop(pid, None)
                continue
            if not has_balloon:
                dy = 0

            if dx == 0 and dy == 0 and dz == 0:
                if v["prog"] != 0:
                    v["prog"] = 0
                    await broadcast({"type": "veh_sync", "keys": list(struct), "ox": 0, "oy": 0, "oz": 0})
                continue

            # Бур (#00BCD4) автоматически ломает блоки перед собой!
            if drills:
                for dk in drills:
                    bx, by, bz = map(int, dk.split(","))
                    tx, ty, tz = bx + dx, by + dy, bz + dz
                    tk = f"{tx},{ty},{tz}"
                    if tk in blocks and tk not in struct:
                        blocks.pop(tk, None)
                        await broadcast({"type": "block", "x": tx, "y": ty, "z": tz, "color": None})

            blocked = False
            for vk in struct:
                vx, vy, vz = map(int, vk.split(","))
                if abs(vx + dx) > 80 or abs(vy + dy) > 80 or abs(vz + dz) > 80:
                    blocked = True
                    break
                nk = f"{vx+dx},{vy+dy},{vz+dz}"
                if nk in blocks and nk not in struct:
                    blocked = True
                    break

            if blocked:
                v["prog"] = 0
                await broadcast({"type": "veh_sync", "keys": list(struct), "ox": 0, "oy": 0, "oz": 0})
                continue

            v["prog"] += 3.5 * dt
            if v["prog"] >= 1.0:
                v["prog"] -= 1.0
                moved_data = {vk: blocks.pop(vk) for vk in struct}
                new_keys = []
                for vk, bcol in moved_data.items():
                    vx, vy, vz = map(int, vk.split(","))
                    nk = f"{vx+dx},{vy+dy},{vz+dz}"
                    blocks[nk] = bcol
                    new_keys.append(nk)
                wx, wy, wz = map(int, v["wheel"].split(","))
                v["wheel"] = f"{wx+dx},{wy+dy},{wz+dz}"
                await broadcast({
                    "type": "veh_step", "old": list(struct),
                    "new_blocks": {k: blocks[k] for k in new_keys},
                    "dx": dx, "dy": dy, "dz": dz,
                    "ox": dx * v["prog"], "oy": dy * v["prog"], "oz": dz * v["prog"]
                })
            else:
                await broadcast({"type": "veh_sync", "keys": list(struct), "ox": dx * v["prog"], "oy": dy * v["prog"], "oz": dz * v["prog"]})

        # 2. Лифтовой шкив / Лебёдка (#3F51B5)
        for ekey, ev in list(elevators.items()):
            if ekey not in blocks:
                elevators.pop(ekey, None)
                continue
            struct, _, _ = get_slime_structure(ekey, require_wheel=False)
            dy = ev["dir"]
            can_up = True
            for sk in struct:
                sx, sy, sz = map(int, sk.split(","))
                nk = f"{sx},{sy+dy},{sz}"
                if abs(sy + dy) > 80 or (nk in blocks and nk not in struct):
                    can_up = False
                    break
            if not can_up or ev["moved"] >= 8:
                elevators.pop(ekey, None)
                continue
            ev["moved"] += 1
            moved_data = {sk: blocks.pop(sk) for sk in struct}
            new_keys = []
            for sk, bcol in moved_data.items():
                sx, sy, sz = map(int, sk.split(","))
                nk = f"{sx},{sy+dy},{sz}"
                blocks[nk] = bcol
                new_keys.append(nk)
            ex, ey, ez = map(int, ekey.split(","))
            elevators.pop(ekey, None)
            elevators[f"{ex},{ey+dy},{ez}"] = ev
            await broadcast({"type": "veh_step", "old": list(struct), "new_blocks": {k: blocks[k] for k in new_keys}, "dx": 0, "dy": dy, "dz": 0, "ox": 0, "oy": 0, "oz": 0})
        # 3. Вращающийся подшипник (#009688) и Магнит (#D500F9)
        if bearings:
            rot_list = []
            for bkey in list(bearings.keys()):
                if bkey not in blocks:
                    bearings.pop(bkey, None)
                    continue
                bearings[bkey]["angle"] += 2.2 * dt
                ang = bearings[bkey]["angle"]
                struct, _, _ = get_slime_structure(bkey, require_wheel=False)
                bx, by, bz = map(int, bkey.split(","))
                rot_list.append({"cx": bx, "cy": by, "cz": bz, "ang": ang, "keys": [k for k in struct if k != bkey]})
            if rot_list:
                await broadcast({"type": "bearings", "list": rot_list})

        if magnets:
            mag_effects = []
            for mkey, mode in list(magnets.items()):
                if mkey not in blocks:
                    magnets.pop(mkey, None)
                    continue
                mx, my, mz = map(int, mkey.split(","))
                mag_effects.append({"x": mx, "y": my, "z": mz, "mode": mode})
                for mid, m in mobs.items():
                    d = math.hypot(m["x"] - mx, m["z"] - mz)
                    if 0.8 < d < 7.0:
                        ang = math.atan2(mz - m["z"], mx - m["x"])
                        sign = 1 if mode == "pull" else -1
                        m["x"] += math.cos(ang) * 4.0 * dt * sign
                        m["z"] += math.sin(ang) * 4.0 * dt * sign
            if mag_effects:
                await broadcast({"type": "magnets", "list": mag_effects})

        # 4. Поршни на все 6 сторон (N, S, E, W, U, D)
        if piston_timer >= 0.65:
            piston_timer = 0.0
            changes = []
            for k, val in [(k, v) for k, v in list(blocks.items()) if v.startswith("#9C27B0")]:
                parts = val.split(":")
                dx, dy, dz = DIRS.get(parts[1] if len(parts) > 1 else "N", (0, 0, -1))
                px, py, pz = map(int, k.split(","))
                chain = []
                for step in range(1, 7):
                    nk = f"{px + dx*step},{py + dy*step},{pz + dz*step}"
                    if nk in blocks:
                        if blocks[nk].startswith("#9C27B0"):
                            chain = []
                            break
                        chain.append((px + dx*step, py + dy*step, pz + dz*step, blocks[nk]))
                    else:
                        for bx, by, bz, bcol in reversed(chain):
                            blocks.pop(f"{bx},{by},{bz}", None)
                            blocks[f"{bx+dx},{by+dy},{bz+dz}"] = bcol
                            changes.append({"x": bx, "y": by, "z": bz, "color": None})
                            changes.append({"x": bx+dx, "y": by+dy, "z": bz+dz, "color": bcol})
                        break
            for ch in changes:
                await broadcast({"type": "block", **ch})

        # 5. ИИ Мобов (Блейз 2.0 со щитами и Волчак)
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
            elif msg["type"] == "restore_world":
                saved = msg.get("blocks")
                if isinstance(saved, dict) and len(saved) > 5:
                    blocks.clear()
                    blocks.update(saved)
                    with open(SAVE_FILE, "w", encoding="utf-8") as f:
                        json.dump(blocks, f)
                    await broadcast({"type": "world_reload", "blocks": blocks})
                    await broadcast({"type": "chat", "nick": "Система", "text": "♻️ Мир восстановлен из резервной копии!"})
            elif msg["type"] == "color" and player_id in players:
                players[player_id]["c1"] = msg.get("c1", "#ff0055")
                players[player_id]["c2"] = msg.get("c2", "#00ddff")
                await broadcast({"type": "players", "players": players})
            elif msg["type"] == "move" and player_id in players:
                players[player_id].update({"x": msg["x"], "y": msg["y"], "z": msg["z"]})
                await broadcast({"type": "players", "players": players})
            elif msg["type"] == "block":
                if abs(msg["x"]) > 80 or abs(msg["y"]) > 80 or abs(msg["z"]) > 80:
                    continue
                key = f"{msg['x']},{msg['y']},{msg['z']}"
                if msg["color"] is None:
                    blocks.pop(key, None)
                    elevators.pop(key, None)
                    bearings.pop(key, None)
                    magnets.pop(key, None)
                else:
                    blocks[key] = msg["color"]
                await broadcast({"type": "block", "x": msg["x"], "y": msg["y"], "z": msg["z"], "color": msg["color"]})
            elif msg["type"] == "interact" and player_id in players:
                key = f"{msg['x']},{msg['y']},{msg['z']}"
                if player_id in vehicles:
                    v = vehicles.pop(player_id)
                    struct, _, _ = get_slime_structure(v["wheel"], require_wheel=False)
                    await broadcast({"type": "veh_sync", "keys": list(struct), "ox": 0, "oy": 0, "oz": 0})
                    await ws.send(json.dumps({"type": "driving", "active": False, "rot": False}))
                    continue
                if key not in blocks:
                    continue
                col = blocks[key].split(":")[0]
                if col in ("#FF9800", "#1DE9B6"): # Руль 1 или Руль 2.0
                    struct, _, _ = get_slime_structure(key, require_wheel=True)
                    if struct:
                        is_rot = (col == "#1DE9B6")
                        vehicles[player_id] = {"wheel": key, "dx": 0, "dy": 0, "dz": 0, "prog": 0.0, "is_rot": is_rot}
                        await ws.send(json.dumps({"type": "driving", "active": True, "rot": is_rot}))
                    else:
                        await ws.send(json.dumps({"type": "chat", "nick": "Система", "text": "Приклей через Слизь Колёса или Воздушный шар!"}))
                elif col == "#3F51B5": # Лифтовой шкив / Лебёдка
                    if key in elevators:
                        elevators.pop(key, None)
                    else:
                        elevators[key] = {"dir": 1 if msg.get("up", True) else -1, "moved": 0}
                elif col == "#009688": # Вращающийся подшипник
                    if key in bearings:
                        bearings.pop(key, None)
                        await broadcast({"type": "bearings", "list": []})
                    else:
                        bearings[key] = {"angle": 0.0}
                elif col == "#D500F9": # Магнит (переключает Притяжение / Отталкивание / Выкл)
                    cur = magnets.get(key)
                    if cur is None:
                        magnets[key] = "pull"
                        await ws.send(json.dumps({"type": "chat", "nick": "Магнит", "text": "🔵 Режим ПРИТЯЖЕНИЯ включён"}))
                    elif cur == "pull":
                        magnets[key] = "push"
                        await ws.send(json.dumps({"type": "chat", "nick": "Магнит", "text": "🔴 Режим ОТТАЛКИВАНИЯ включён"}))
                    else:
                        magnets.pop(key, None)
                        await broadcast({"type": "magnets", "list": []})
                        await ws.send(json.dumps({"type": "chat", "nick": "Магнит", "text": "⚪ Магнит выключен"}))
            elif msg["type"] == "drive_input" and player_id in vehicles:
                vehicles[player_id]["dx"] = max(-1, min(1, int(msg.get("dx", 0))))
                vehicles[player_id]["dy"] = max(-1, min(1, int(msg.get("dy", 0))))
                vehicles[player_id]["dz"] = max(-1, min(1, int(msg.get("dz", 0))))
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
