import asyncio
import json
import math
import os
import random
from aiohttp import web

SAVE_FILE = "world_save.json"
MAX_PLAYERS = 24

# --- СОСТОЯНИЕ МИРА ---
world_blocks = {}      # "x,y,z" -> {"type": str, "dir": int}
players = {}           # ws -> dict с данными игрока и внешностью
vehicles = {}          # id -> {"blocks": [...], "x": float, "y": float, "z": float, "yaw": float}
projectiles = []       # снаряды (блейз 2.0 и т.д.)

RACES = {
    "human":  {"name": "Человек", "hp": 100, "speed": 1.0,  "jump": 1.0,  "scale": 1.0},
    "elf":    {"name": "Эльф",    "hp": 85,  "speed": 1.32, "jump": 1.25, "scale": 0.96},
    "cyborg": {"name": "Киборг",  "hp": 150, "speed": 1.12, "jump": 1.1,  "scale": 1.04},
    "golem":  {"name": "Голем",   "hp": 220, "speed": 0.85, "jump": 0.9,  "scale": 1.28},
}

def key_str(x, y, z):
    return f"{int(x)},{int(y)},{int(z)}"

def save_world_to_disk():
    try:
        with open(SAVE_FILE, "w", encoding="utf-8") as f:
            json.dump({"blocks": world_blocks}, f)
    except Exception as e:
        print("Ошибка сохранения:", e)

def generate_initial_world():
    world_blocks.clear()
    for x in range(-28, 29):
        for z in range(-28, 29):
            h = int(math.sin(x * 0.14) * 2 + math.cos(z * 0.14) * 2)
            for y in range(-3, h + 1):
                if y == h:
                    btype = "grass"
                elif y >= h - 2:
                    btype = "dirt"
                else:
                    btype = "stone"
                world_blocks[key_str(x, y, z)] = {"type": btype, "dir": 0}
    save_world_to_disk()

def load_world_from_disk():
    if os.path.exists(SAVE_FILE):
        try:
            with open(SAVE_FILE, "r", encoding="utf-8") as f:
                data = json.load(f)
                loaded = data.get("blocks", {})
                if loaded:
                    world_blocks.clear()
                    world_blocks.update(loaded)
                    print(f"Мир загружен: {len(world_blocks)} блоков")
                    return
        except Exception as e:
            print("Ошибка чтения сохранения:", e)
    generate_initial_world()
async def broadcast(msg, exclude=None):
    if not players:
        return
    raw = json.dumps(msg)
    dead = []
    for ws in list(players.keys()):
        if ws is exclude:
            continue
        try:
            await ws.send_str(raw)
        except Exception:
            dead.append(ws)
    for ws in dead:
        players.pop(ws, None)

def get_connected_contraption(sx, sy, sz, max_blocks=64):
    visited = set()
    queue = [(sx, sy, sz)]
    result = []
    while queue and len(result) < max_blocks:
        cx, cy, cz = queue.pop(0)
        k = key_str(cx, cy, cz)
        if k in visited or k not in world_blocks:
            continue
        b = world_blocks[k]
        if b["type"] in ("grass", "dirt", "stone"):
            continue
        visited.add(k)
        result.append((cx, cy, cz, b))
        for dx, dy, dz in ((1,0,0),(-1,0,0),(0,1,0),(0,-1,0),(0,0,1),(0,0,-1)):
            queue.append((cx + dx, cy + dy, cz + dz))
    return result

async def handle_player_message(ws, data):
    p = players.get(ws)
    if not p:
        return
    mtype = data.get("type")

    # Настройка персонажа и расы (поддержка любых кастомных параметров)
    if mtype == "set_profile":
        race_id = data.get("race", "human")
        base = RACES.get(race_id, RACES["human"])
        p["name"] = str(data.get("name", p["name"]))[:20] or "Игрок"
        p["race"] = race_id
        p["customRaceName"] = str(data.get("customRaceName", base["name"]))[:24]
        p["appearance"] = data.get("appearance", p.get("appearance", {}))
        p["maxHp"] = max(50, min(500, int(data.get("maxHp", base["hp"]))))
        p["hp"] = p["maxHp"]
        p["speed"] = max(0.5, min(2.5, float(data.get("speed", base["speed"]))))
        p["jump"] = max(0.5, min(2.5, float(data.get("jump", base["jump"]))))
        p["scale"] = max(0.6, min(1.8, float(data.get("scale", base["scale"]))))
        await broadcast({"type": "player_update", "player": p})

    elif mtype == "move":
        p["x"] = float(data.get("x", p["x"]))
        p["y"] = float(data.get("y", p["y"]))
        p["z"] = float(data.get("z", p["z"]))
        p["yaw"] = float(data.get("yaw", p["yaw"]))
        p["pitch"] = float(data.get("pitch", p["pitch"]))
        await broadcast({
            "type": "player_move",
            "id": p["id"], "x": p["x"], "y": p["y"], "z": p["z"],
            "yaw": p["yaw"], "pitch": p["pitch"]
        }, exclude=ws)

    elif mtype == "place_block":
        bx, by, bz = int(data["x"]), int(data["y"]), int(data["z"])
        btype = str(data.get("block", "stone"))
        bdir = int(data.get("dir", 0)) % 4
        k = key_str(bx, by, bz)
        world_blocks[k] = {"type": btype, "dir": bdir}
        await broadcast({"type": "block_set", "x": bx, "y": by, "z": bz, "block": btype, "dir": bdir})

    elif mtype == "break_block":
        bx, by, bz = int(data["x"]), int(data["y"]), int(data["z"])
        k = key_str(bx, by, bz)
        if k in world_blocks:
            del world_blocks[k]
            await broadcast({"type": "block_remove", "x": bx, "y": by, "z": bz})

    elif mtype == "activate_block":
        bx, by, bz = int(data["x"]), int(data["y"]), int(data["z"])
        k = key_str(bx, by, bz)
        b = world_blocks.get(k)
        if not b:
            return
        # Поршень толкает линию до 8 блоков
        if b["type"] == "piston":
            dirs = [(0,0,-1),(1,0,0),(0,0,1),(-1,0,0)]
            dx, dy, dz = dirs[b.get("dir", 0) % 4]
            chain = []
            for step in range(1, 9):
                ck = key_str(bx + dx*step, by + dy*step, bz + dz*step)
                if ck in world_blocks:
                    chain.append((bx + dx*step, by + dy*step, bz + dz*step, world_blocks[ck]))
                else:
                    break
            if chain and len(chain) < 8:
                for cx, cy, cz, cb in reversed(chain):
                    del world_blocks[key_str(cx, cy, cz)]
                    world_blocks[key_str(cx+dx, cy+dy, cz+dz)] = cb
                    await broadcast({"type": "block_remove", "x": cx, "y": cy, "z": cz})
                    await broadcast({"type": "block_set", "x": cx+dx, "y": cy+dy, "z": cz+dz, "block": cb["type"], "dir": cb["dir"]})
        # Бур ломает 3x3 перед собой
        elif b["type"] == "drill":
            for ox in (-1, 0, 1):
                for oz in (-1, 0, 1):
                    tk = key_str(bx + ox, by - 1, bz + oz)
                    if tk in world_blocks:
                        del world_blocks[tk]
                        await broadcast({"type": "block_remove", "x": bx+ox, "y": by-1, "z": bz+oz})

    elif mtype == "move_contraption":
        sx, sy, sz = int(data["x"]), int(data["y"]), int(data["z"])
        dx, dz = int(data.get("dx", 0)), int(data.get("dz", 0))
        parts = get_connected_contraption(sx, sy, sz)
        if not parts:
            return
        # Проверка, что путь свободен
        old_keys = {key_str(x, y, z) for x, y, z, _ in parts}
        for x, y, z, _ in parts:
            nk = key_str(x + dx, y, z + dz)
            if nk in world_blocks and nk not in old_keys:
                return
        for x, y, z, _ in parts:
            del world_blocks[key_str(x, y, z)]
            await broadcast({"type": "block_remove", "x": x, "y": y, "z": z})
        for x, y, z, cb in parts:
            world_blocks[key_str(x + dx, y, z + dz)] = cb
            await broadcast({"type": "block_set", "x": x + dx, "y": y, "z": z + dz, "block": cb["type"], "dir": cb["dir"]})

    elif mtype == "attack":
        tx, ty, tz = float(data["x"]), float(data["y"]), float(data["z"])
        dmg = int(data.get("damage", 15))
        for other_ws, op in list(players.items()):
            if other_ws is ws:
                continue
            dist = math.dist((tx, ty, tz), (op["x"], op["y"], op["z"]))
            if dist < 2.8:
                op["hp"] = max(0, op["hp"] - dmg)
                if op["hp"] == 0:
                    op["hp"] = op["maxHp"]
                    op["x"], op["y"], op["z"] = 0.0, 6.0, 0.0
                await broadcast({"type": "player_update", "player": op})

    elif mtype == "chat":
        txt = str(data.get("text", "")).strip()[:200]
        if txt:
            await broadcast({"type": "chat", "name": p["name"], "text": txt})

    elif mtype == "load_world_file":
        blocks_list = data.get("blocks", [])
        if isinstance(blocks_list, list) and len(blocks_list) <= 250000:
            world_blocks.clear()
            for item in blocks_list:
                k = key_str(item["x"], item["y"], item["z"])
                world_blocks[k] = {"type": str(item["type"]), "dir": int(item.get("dir", 0))}
            save_world_to_disk()
            await broadcast({"type": "world_full", "blocks": world_blocks})
async def background_loop():
    tick = 0
    while True:
        await asyncio.sleep(1.0)
        tick += 1
        # Автосохранение каждые 30 секунд, если кто-то есть на сервере
        if players and tick % 30 == 0:
            save_world_to_disk()

async def websocket_handler(request):
    ws = web.WebSocketResponse(max_msg_size=16 * 1024 * 1024)
    await ws.prepare(request)

    pid = f"p_{random.randint(10000, 99999)}"
    player_data = {
        "id": pid,
        "name": f"Игрок_{pid[-3:]}",
        "race": "human",
        "customRaceName": "Человек",
        "appearance": {
            "skin": "#f1c27d",
            "shirt": "#3b82f6",
            "pants": "#1e293b",
            "eyes": "#38bdf8",
            "headgear": "none",
            "aura": "none"
        },
        "x": 0.0, "y": 6.0, "z": 0.0,
        "yaw": 0.0, "pitch": 0.0,
        "hp": 100, "maxHp": 100,
        "speed": 1.0, "jump": 1.0, "scale": 1.0
    }
    players[ws] = player_data

    # Отправляем новому игроку весь мир и список всех игроков
    await ws.send_str(json.dumps({
        "type": "init",
        "selfId": pid,
        "blocks": world_blocks,
        "players": {p["id"]: p for p in players.values()}
    }))
    await broadcast({"type": "player_join", "player": player_data}, exclude=ws)

    try:
        async for msg in ws:
            if msg.type == web.WSMsgType.TEXT:
                try:
                    data = json.loads(msg.data)
                    await handle_player_message(ws, data)
                except Exception as e:
                    print("Ошибка сообщения:", e)
    finally:
        left = players.pop(ws, None)
        if left:
            await broadcast({"type": "player_leave", "id": left["id"]})
        # Когда последний игрок выходит — сразу сохраняем мир на диск!
        if not players:
            save_world_to_disk()
            print("Все игроки вышли — мир сохранён.")
    return ws

async def index_handler(request):
    return web.FileResponse("index.html")

async def on_startup(app):
    load_world_from_disk()
    app["bg_task"] = asyncio.create_task(background_loop())

async def on_cleanup(app):
    save_world_to_disk()
    app["bg_task"].cancel()

app = web.Application(client_max_size=16 * 1024 * 1024)
app.on_startup.append(on_startup)
app.on_cleanup.append(on_cleanup)
app.router.add_get("/", index_handler)
app.router.add_get("/ws", websocket_handler)

if __name__ == "__main__":
    port = int(os.environ.get("PORT", 10000))
    web.run_app(app, host="0.0.0.0", port=port)
