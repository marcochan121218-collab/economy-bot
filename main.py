from flask import Flask
import threading
app = Flask(__name__)
@app.route('/')
def home():
    return "Bot is alive!"
def run_web():
    app.run(host='0.0.0.0', port=8080)
threading.Thread(target=run_web, daemon=True).start()
import os
import random
import time
from datetime import datetime, timedelta, timezone
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

DB_PATH = "economy.db"
HK_TZ = timezone(timedelta(hours=8))

# 簽到設定
DAILY_REWARD = 50
DAILY_COOLDOWN = 24 * 60 * 60  # 24 小時

# 聊天掉錢設定
CHAT_DROP_CHANCE = 0.05      # 累積 30 句之後，每句 5% 機率
CHAT_DROP_MIN = 5            # 中獎隨機獲得 5-20 金幣
CHAT_DROP_MAX = 20
CHAT_DROP_MIN_LEN = 3        # 最少訊息字數
CHAT_DROP_NOTIFY = False     # True: 頻道通知 / False: 靜默加錢
CHAT_DROP_NEEDED = 30        # 要累積幾多句唔同嘅句子先開始抽

# /work 設定
WORK_COOLDOWN = 2 * 60 * 60   # 2 小時
WORK_MIN = 10
WORK_MAX = 20
WORK_EVENTS = [
    "幫咖啡店拉花",
    "幫群組修好了一個神奇的 Bug",
    "在便利商店值了大夜班",
    "幫忙外送了十份晚餐",
    "協助整理倉庫",
    "幫學校圖書館排書排到手軟",
    "去夜市幫手擺檔賣雞排",
    "幫阿婆提餸上樓梯",
    "喺奶茶店幫手搖珍珠奶茶",
    "幫隔籬鄰舍遛狗",
    "喺花店幫手包花束",
    "去工地幫手搬磚",
    "喺餐廳幫手洗咗一百隻碗",
    "幫同學補習數學",
    "喺戲院幫手賣爆谷",
    "去農場幫手摘菜",
    "喺寵物店幫手沖涼",
    "幫公司影印咗成疊文件",
    "喺書店幫手上架新書",
    "去街市幫手叫賣",
]

# /rob 設定
ROB_DAILY_LIMIT = 2           # 每天最多 2 次（HKT 00:00 重置）
ROB_SUCCESS_RATE = 0.30       # 30% 成功率
ROB_MIN_AMOUNT = 100          # 最少搶奪金額
ROB_MAX_AMOUNT = 1000         # 最多搶奪金額

# /coinflip 設定
COINFLIP_COST = 50            # 每次花費 $50
COINFLIP_WIN_RATE = 0.05      # 5% 機率
COINFLIP_BASE_JACKPOT = 300   # 基礎大獎 $300
COINFLIP_THRESHOLD = 9        # 第 10 次起開始累進加碼
COINFLIP_BONUS_STEP = 20      # 第 10 次後每次 +$20
COINFLIP_PITY = 30            # 第 30 次保底必中

# 限時紅包預設金額
REDPACKET_DEFAULT_MIN = 80
REDPACKET_DEFAULT_MAX = 200

DEFAULT_SHOP_ITEMS = [
    ("coffee", "冰拿鐵", 50, "提神醒腦的小飲料"),
    ("ticket", "抽獎券", 150, "活動用的紀念抽獎券"),
    ("badge", "閃亮徽章", 500, "顯示在背包裡的榮譽徽章"),
]

class EconomyBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = True
        super().__init__(command_prefix="!", intents=intents)
        self.chat_cooldowns: dict[tuple[int, int], float] = {}
        self.chat_counts: dict[tuple[int, int], int] = {}
        self.chat_seen: dict[tuple[int, int], set] = {}

    async def setup_hook(self):
        await self.init_db()
        await self.tree.sync()

    async def init_db(self):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("PRAGMA journal_mode=WAL;")
            await db.execute("""
                CREATE TABLE IF NOT EXISTS users (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    display_name TEXT NOT NULL,
                    balance INTEGER NOT NULL DEFAULT 0,
                    last_daily INTEGER NOT NULL DEFAULT 0,
                    last_work INTEGER NOT NULL DEFAULT 0,
                    last_rob INTEGER NOT NULL DEFAULT 0,
                    rob_date TEXT NOT NULL DEFAULT '',
                    rob_count INTEGER NOT NULL DEFAULT 0,
                    cf_plays INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id)
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS shop_items (
                    guild_id INTEGER NOT NULL,
                    item_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    price INTEGER NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (guild_id, item_id)
                )
            """)
            await db.execute("""
                CREATE TABLE IF NOT EXISTS inventory (
                    guild_id INTEGER NOT NULL,
                    user_id INTEGER NOT NULL,
                    item_id TEXT NOT NULL,
                    item_name TEXT NOT NULL,
                    quantity INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (guild_id, user_id, item_id)
                )
            """)

            async with db.execute("PRAGMA table_info(users)") as cur:
                cols = {row[1] for row in await cur.fetchall()}

            migrations = [
                ("last_work", "INTEGER NOT NULL DEFAULT 0"),
                ("last_rob", "INTEGER NOT NULL DEFAULT 0"),
                ("rob_date", "TEXT NOT NULL DEFAULT ''"),
                ("rob_count", "INTEGER NOT NULL DEFAULT 0"),
                ("cf_plays", "INTEGER NOT NULL DEFAULT 0"),
            ]
            for col_name, col_def in migrations:
                if col_name not in cols:
                    await db.execute(f"ALTER TABLE users ADD COLUMN {col_name} {col_def}")
            await db.commit()

bot = EconomyBot()

def is_guild_owner(interaction: discord.Interaction) -> bool:
    return interaction.guild is not None and interaction.user.id == interaction.guild.owner_id

def calc_coinflip_prize(play_count: int) -> int:
    if play_count <= COINFLIP_THRESHOLD:
        return COINFLIP_BASE_JACKPOT
    return COINFLIP_BASE_JACKPOT + (play_count - COINFLIP_THRESHOLD) * COINFLIP_BONUS_STEP

async def ensure_user(db: aiosqlite.Connection, guild_id: int, member: discord.abc.User):
    display_name = getattr(member, "display_name", member.name)
    await db.execute("""
        INSERT INTO users (guild_id, user_id, display_name, balance, last_daily)
        VALUES (?, ?, ?, 0, 0)
        ON CONFLICT(guild_id, user_id) DO UPDATE SET display_name = excluded.display_name
    """, (guild_id, member.id, display_name))

async def ensure_default_shop(db: aiosqlite.Connection, guild_id: int):
    async with db.execute("SELECT COUNT(*) FROM shop_items WHERE guild_id = ?", (guild_id,)) as cur:
        (count,) = await cur.fetchone()
    if count == 0:
        await db.executemany("""
            INSERT INTO shop_items (guild_id, item_id, name, price, description)
            VALUES (?, ?, ?, ?, ?)
        """, [(guild_id, i, n, p, d) for i, n, p, d in DEFAULT_SHOP_ITEMS])
        await db.commit()

async def item_autocomplete(interaction: discord.Interaction, current: str):
    if not interaction.guild:
        return []
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_default_shop(db, interaction.guild.id)
        async with db.execute(
            "SELECT item_id, name, price FROM shop_items WHERE guild_id = ? ORDER BY price ASC",
            (interaction.guild.id,)
        ) as cur:
            rows = await cur.fetchall()

    current_lower = current.lower()
    choices = []
    for item_id, name, price in rows:
        label = f"{name}（{price:,} 金幣）"
        if current_lower in name.lower() or current_lower in label.lower() or current_lower in item_id.lower():
            choices.append(app_commands.Choice(name=label[:100], value=item_id))
    return choices[:25]

# --- 聊天掉錢：累積 30 句唔同句子，之後每句 5% ---
@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return

    content = message.content.strip()
    if len(content) >= CHAT_DROP_MIN_LEN:
        key = (message.guild.id, message.author.id)
        seen = bot.chat_seen.setdefault(key, set())

        # 防作弊：講過嘅句子唔計
        if content not in seen:
            seen.add(content)
            if len(seen) > 100:
                seen.pop()
            bot.chat_counts[key] = bot.chat_counts.get(key, 0) + 1

        if bot.chat_counts.get(key, 0) >= CHAT_DROP_NEEDED:
            if random.random() < CHAT_DROP_CHANCE:
                reward = random.randint(CHAT_DROP_MIN, CHAT_DROP_MAX)
                async with aiosqlite.connect(DB_PATH) as db:
                    await db.execute("BEGIN IMMEDIATE")
                    await ensure_user(db, message.guild.id, message.author)
                    await db.execute("""
                        UPDATE users SET balance = balance + ?
                        WHERE guild_id = ? AND user_id = ?
                    """, (reward, message.guild.id, message.author.id))
                    await db.commit()

                # 中獎後重置
                bot.chat_counts[key] = 0
                bot.chat_seen[key] = set()

                if CHAT_DROP_NOTIFY:
                    try:
                        await message.channel.send(
                            f"💰 {message.author.display_name} 聊天時撿到了 **{reward}** 金幣！",
                            delete_after=8,
                        )
                    except discord.Forbidden:
                        pass

    await bot.process_commands(message)

# --- 玩家指令 ---
@bot.tree.command(name="balance", description="查詢自己或指定玩家的金幣餘額")
@app_commands.describe(member="要查詢的玩家（不填則查詢自己）")
async def balance(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_user(db, interaction.guild_id, target)
        await db.commit()
        async with db.execute(
            "SELECT balance FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, target.id)
        ) as cur:
            (bal,) = await cur.fetchone()

    await interaction.response.send_message(f"💰 **{target.display_name}** 目前擁有 **{bal:,}** 金幣。")

@bot.tree.command(name="daily", description="每日簽到領取金幣")
async def daily(interaction: discord.Interaction):
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)
        async with db.execute(
            "SELECT last_daily FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, interaction.user.id)
        ) as cur:
            (last_daily,) = await cur.fetchone()

        remaining = DAILY_COOLDOWN - (now - last_daily)
        if remaining > 0:
            await db.rollback()
            hours, rem = divmod(remaining, 3600)
            minutes = rem // 60
            await interaction.response.send_message(
                f"⏳ 你已經簽到過囉！請在 **{hours} 小時 {minutes} 分鐘**後再來。",
                ephemeral=True
            )
            return

        await db.execute("""
            UPDATE users SET balance = balance + ?, last_daily = ?
            WHERE guild_id = ? AND user_id = ?
        """, (DAILY_REWARD, now, interaction.guild_id, interaction.user.id))
        await db.commit()

    await interaction.response.send_message(
        f"🎉 **{interaction.user.display_name}** 簽到成功，獲得 **{DAILY_REWARD:,}** 金幣！"
    )

@bot.tree.command(name="work", description="打工賺取金幣（每 2 小時一次）")
async def work(interaction: discord.Interaction):
    now = int(time.time())
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)
        async with db.execute(
            "SELECT last_work FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, interaction.user.id)
        ) as cur:
            (last_work,) = await cur.fetchone()

        remaining = WORK_COOLDOWN - (now - last_work)
        if remaining > 0:
            await db.rollback()
            hours, rem = divmod(remaining, 3600)
            minutes = rem // 60
            await interaction.response.send_message(
                f"⏳ 你剛剛才打過工，先休息一下！請在 **{hours} 小時 {minutes} 分**後再來。",
                ephemeral=True
            )
            return

        earned = random.randint(WORK_MIN, WORK_MAX)
        event = random.choice(WORK_EVENTS)
        await db.execute("""
            UPDATE users SET balance = balance + ?, last_work = ?
            WHERE guild_id = ? AND user_id = ?
        """, (earned, now, interaction.guild_id, interaction.user.id))
        await db.commit()

    await interaction.response.send_message(
        f"💼 **{interaction.user.display_name}** {event}，賺到了 **{earned:,}** 金幣！"
    )

@bot.tree.command(name="rob", description="嘗試搶劫其他玩家（每天 2 次，30% 成功，失敗賠雙倍）")
@app_commands.describe(member="目標玩家", amount="想搶奪的金幣數量（100~1000）")
async def rob(
    interaction: discord.Interaction,
    member: discord.Member,
    amount: app_commands.Range[int, ROB_MIN_AMOUNT, ROB_MAX_AMOUNT],
):
    if member.id == interaction.user.id:
        await interaction.response.send_message("❌ 不能搶劫自己。", ephemeral=True)
        return
    if member.bot:
        await interaction.response.send_message("❌ 不能搶劫機器人。", ephemeral=True)
        return

    today = datetime.now(HK_TZ).strftime("%Y-%m-%d")
    penalty = amount * 2

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)
        await ensure_user(db, interaction.guild_id, member)

        async with db.execute(
            "SELECT balance, rob_date, rob_count FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, interaction.user.id)
        ) as cur:
            robber_bal, rob_date, rob_count = await cur.fetchone()

        if rob_date != today:
            rob_count = 0

        if rob_count >= ROB_DAILY_LIMIT:
            await db.rollback()
            await interaction.response.send_message(
                f"⏳ 你今天的 **{ROB_DAILY_LIMIT}** 次搶劫額度已經用完囉！請明天再試。",
                ephemeral=True
            )
            return

        if robber_bal < penalty:
            await db.rollback()
            await interaction.response.send_message(
                f"❌ 你必須至少擁有 **{penalty:,}** 金幣（搶奪金額的雙倍）才能承擔失敗賠償！",
                ephemeral=True
            )
            return

        async with db.execute(
            "SELECT balance FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, member.id)
        ) as cur:
            (target_bal,) = await cur.fetchone()

        if target_bal < amount:
            await db.rollback()
            await interaction.response.send_message(
                f"❌ **{member.display_name}** 身上的金幣不足 **{amount:,}**，換個目標或減少金額吧！",
                ephemeral=True
            )
            return

        new_count = rob_count + 1
        remaining_tries = ROB_DAILY_LIMIT - new_count

        if random.random() < ROB_SUCCESS_RATE:
            await db.execute(
                "UPDATE users SET balance = balance - ? WHERE guild_id = ? AND user_id = ?",
                (amount, interaction.guild_id, member.id)
            )
            await db.execute("""
                UPDATE users SET balance = balance + ?, rob_date = ?, rob_count = ?
                WHERE guild_id = ? AND user_id = ?
            """, (amount, today, new_count, interaction.guild_id, interaction.user.id))
            await db.commit()
            await interaction.response.send_message(
                f"🥷 **{interaction.user.display_name}** 成功偷襲了 **{member.display_name}**，"
                f"搶走了 **{amount:,}** 金幣！（今日剩餘 **{remaining_tries}** 次）"
            )
        else:
            await db.execute("""
                UPDATE users SET balance = balance - ?, rob_date = ?, rob_count = ?
                WHERE guild_id = ? AND user_id = ?
            """, (penalty, today, new_count, interaction.guild_id, interaction.user.id))
            await db.execute(
                "UPDATE users SET balance = balance + ? WHERE guild_id = ? AND user_id = ?",
                (penalty, interaction.guild_id, member.id)
            )
            await db.commit()
            await interaction.response.send_message(
                f"🚓 **{interaction.user.display_name}** 搶劫 **{member.display_name}** 失敗被抓包！"
                f"雙倍賠償了 **{penalty:,}** 金幣給對方。（今日剩餘 **{remaining_tries}** 次）"
            )

@bot.tree.command(name="coinflip", description="花費 $50 挑戰 5% 累進大獎（第 10 次起加碼，第 30 次保底必中）！")
async def coinflip(interaction: discord.Interaction):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)

        cur = await db.execute("""
            UPDATE users SET balance = balance - ?
            WHERE guild_id = ? AND user_id = ? AND balance >= ?
        """, (COINFLIP_COST, interaction.guild_id, interaction.user.id, COINFLIP_COST))
        if cur.rowcount == 0:
            await db.rollback()
            await interaction.response.send_message(
                f"❌ 餘額不足！每次遊玩需要 **${COINFLIP_COST}**。",
                ephemeral=True
            )
            return

        async with db.execute(
            "SELECT cf_plays FROM users WHERE guild_id = ? AND user_id = ?",
            (interaction.guild_id, interaction.user.id)
        ) as cur:
            (plays,) = await cur.fetchone()

        current_play = plays + 1
        is_pity = current_play >= COINFLIP_PITY
        is_win = is_pity or (random.random() < COINFLIP_WIN_RATE)

        if is_win:
            prize = calc_coinflip_prize(current_play)
            await db.execute("""
                UPDATE users SET balance = balance + ?, cf_plays = 0
                WHERE guild_id = ? AND user_id = ?
            """, (prize, interaction.guild_id, interaction.user.id))
            await db.commit()
            tag = "（✨ 保底必中！）" if is_pity else ""
            await interaction.response.send_message(
                f"🎉 恭喜 **{interaction.user.display_name}** 在第 **{current_play}** 次遊玩抽中大獎{tag}，"
                f"抱走 **${prize:,}**！（累計次數已重置）"
            )
        else:
            await db.execute(
                "UPDATE users SET cf_plays = ? WHERE guild_id = ? AND user_id = ?",
                (current_play, interaction.guild_id, interaction.user.id)
            )
            await db.commit()

            next_prize = calc_coinflip_prize(current_play + 1)
            remaining_pity = COINFLIP_PITY - current_play
            if current_play < COINFLIP_THRESHOLD:
                status = (
                    f"目前大獎：**${COINFLIP_BASE_JACKPOT:,}**"
                    f"（第 {COINFLIP_THRESHOLD + 1} 次起每局 +${COINFLIP_BONUS_STEP}，再 {remaining_pity} 次保底）"
                )
            else:
                status = f"下次抽中可獲得：**${next_prize:,}**（再 {remaining_pity} 次保底）"

            await interaction.response.send_message(
                f"🪙 **{interaction.user.display_name}** 沒中（第 **{current_play}** 次），再接再厲！\n{status}"
            )

@bot.tree.command(name="shop", description="查看群組商店架上的物品")
async def shop(interaction: discord.Interaction):
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_default_shop(db, interaction.guild_id)
        async with db.execute(
            "SELECT name, price, description FROM shop_items WHERE guild_id = ? ORDER BY price ASC",
            (interaction.guild_id,)
        ) as cur:
            items = await cur.fetchall()

    if not items:
        await interaction.response.send_message("🛒 目前商店空空的，沒有上架任何商品。")
        return

    embed = discord.Embed(title="🛒 群組商店", color=discord.Color.gold())
    for name, price, desc in items:
        embed.add_field(name=f"{name} — {price:,} 金幣", value=desc or "沒有說明", inline=False)
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="buy", description="購買商店物品")
@app_commands.describe(item="選擇要購買的商品", quantity="購買數量（預設 1）")
@app_commands.autocomplete(item=item_autocomplete)
async def buy(interaction: discord.Interaction, item: str, quantity: app_commands.Range[int, 1, 999] = 1):
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_default_shop(db, interaction.guild_id)
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)

        async with db.execute(
            "SELECT item_id, name, price FROM shop_items WHERE guild_id = ? AND (item_id = ? OR name = ?)",
            (interaction.guild_id, item, item)
        ) as cur:
            row = await cur.fetchone()

        if not row:
            await db.rollback()
            await interaction.response.send_message("❌ 找不到這個商品。", ephemeral=True)
            return

        item_id, item_name, price = row
        total_cost = price * quantity

        cur = await db.execute("""
            UPDATE users SET balance = balance - ?
            WHERE guild_id = ? AND user_id = ? AND balance >= ?
        """, (total_cost, interaction.guild_id, interaction.user.id, total_cost))

        if cur.rowcount == 0:
            await db.rollback()
            await interaction.response.send_message(
                f"❌ 餘額不足！購買 **{quantity} 個 {item_name}** 需要 **{total_cost:,}** 金幣。",
                ephemeral=True
            )
            return

        await db.execute("""
            INSERT INTO inventory (guild_id, user_id, item_id, item_name, quantity)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, user_id, item_id)
            DO UPDATE SET quantity = quantity + excluded.quantity, item_name = excluded.item_name
        """, (interaction.guild_id, interaction.user.id, item_id, item_name, quantity))
        await db.commit()

    await interaction.response.send_message(
        f"✅ **{interaction.user.display_name}** 花費 **{total_cost:,}** 金幣購買了 **{quantity} 個 {item_name}**！"
    )

@bot.tree.command(name="inventory", description="查看自己或指定玩家的背包")
@app_commands.describe(member="要查詢的玩家（不填則查詢自己）")
async def inventory(interaction: discord.Interaction, member: discord.Member | None = None):
    target = member or interaction.user
    async with aiosqlite.connect(DB_PATH) as db:
        await ensure_user(db, interaction.guild_id, target)
        await db.commit()
        async with db.execute("""
            SELECT item_name, quantity FROM inventory
            WHERE guild_id = ? AND user_id = ? AND quantity > 0
            ORDER BY item_name ASC
        """, (interaction.guild_id, target.id)) as cur:
            items = await cur.fetchall()

    if not items:
        await interaction.response.send_message(f"🎒 **{target.display_name}** 的背包目前是空的。")
        return

    lines = [f"• **{name}** × {qty}" for name, qty in items]
    embed = discord.Embed(title=f"🎒 {target.display_name} 的背包", description="\n".join(lines), color=discord.Color.blue())
    await interaction.response.send_message(embed=embed)

@bot.tree.command(name="pay", description="轉帳金幣給其他玩家")
@app_commands.describe(member="收款玩家", amount="轉帳金額")
async def pay(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 10_000_000]):
    if member.id == interaction.user.id:
        await interaction.response.send_message("❌ 不能轉帳給自己。", ephemeral=True)
        return
    if member.bot:
        await interaction.response.send_message("❌ 不能轉帳給機器人。", ephemeral=True)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, interaction.user)
        await ensure_user(db, interaction.guild_id, member)

        cur = await db.execute("""
            UPDATE users SET balance = balance - ?
            WHERE guild_id = ? AND user_id = ? AND balance >= ?
        """, (amount, interaction.guild_id, interaction.user.id, amount))

        if cur.rowcount == 0:
            await db.rollback()
            await interaction.response.send_message("❌ 你的餘額不足。", ephemeral=True)
            return

        await db.execute("""
            UPDATE users SET balance = balance + ?
            WHERE guild_id = ? AND user_id = ?
        """, (amount, interaction.guild_id, member.id))
        await db.commit()

    await interaction.response.send_message(
        f"💸 **{interaction.user.display_name}** 轉帳了 **{amount:,}** 金幣給 **{member.display_name}**！"
    )

@bot.tree.command(name="leaderboard", description="查看群組金幣排行榜")
async def leaderboard(interaction: discord.Interaction):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute("""
            SELECT user_id, display_name, balance FROM users
            WHERE guild_id = ?
            ORDER BY balance DESC
            LIMIT 10
        """, (interaction.guild_id,)) as cur:
            rows = await cur.fetchall()

    if not rows:
        await interaction.response.send_message("🏆 目前還沒有任何排行資料。")
        return

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for idx, (user_id, stored_name, bal) in enumerate(rows):
        member = interaction.guild.get_member(user_id)
        name = member.display_name if member else stored_name
        prefix = medals[idx] if idx < 3 else f"**{idx + 1}.**"
        lines.append(f"{prefix} **{name}** — {bal:,} 金幣")

    embed = discord.Embed(title="🏆 群組金幣排行榜", description="\n".join(lines), color=discord.Color.gold())
    await interaction.response.send_message(embed=embed)

# --- 商店管理員指令（僅 Owner） ---
@bot.tree.command(name="shop_add", description="【僅群組擁有者】新增或覆蓋商店商品")
@app_commands.check(is_guild_owner)
@app_commands.describe(item_id="商品內部代號（不會對玩家顯示）", name="商品名稱", price="價格", description="商品說明")
async def shop_add(
    interaction: discord.Interaction,
    item_id: str,
    name: str,
    price: app_commands.Range[int, 0, 10_000_000],
    description: str = ""
):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            INSERT INTO shop_items (guild_id, item_id, name, price, description)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(guild_id, item_id)
            DO UPDATE SET name = excluded.name, price = excluded.price, description = excluded.description
        """, (interaction.guild_id, item_id.strip(), name.strip(), price, description.strip()))
        await db.commit()

    await interaction.response.send_message(f"✅ 已上架商品 **{name}**，價格 **{price:,}** 金幣。")

@bot.tree.command(name="shop_price", description="【僅群組擁有者】修改商店商品價格")
@app_commands.check(is_guild_owner)
@app_commands.autocomplete(item=item_autocomplete)
@app_commands.describe(item="要修改的商品", price="新價格")
async def shop_price(interaction: discord.Interaction, item: str, price: app_commands.Range[int, 0, 10_000_000]):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT item_id, name FROM shop_items WHERE guild_id = ? AND (item_id = ? OR name = ?)",
            (interaction.guild_id, item, item)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await interaction.response.send_message("❌ 找不到這個商品。", ephemeral=True)
            return
        item_id, name = row
        await db.execute(
            "UPDATE shop_items SET price = ? WHERE guild_id = ? AND item_id = ?",
            (price, interaction.guild_id, item_id)
        )
        await db.commit()

    await interaction.response.send_message(f"✅ 已將 **{name}** 的價格修改為 **{price:,}** 金幣。")

@bot.tree.command(name="shop_remove", description="【僅群組擁有者】下架商店商品")
@app_commands.check(is_guild_owner)
@app_commands.autocomplete(item=item_autocomplete)
@app_commands.describe(item="要下架的商品")
async def shop_remove(interaction: discord.Interaction, item: str):
    async with aiosqlite.connect(DB_PATH) as db:
        async with db.execute(
            "SELECT item_id, name FROM shop_items WHERE guild_id = ? AND (item_id = ? OR name = ?)",
            (interaction.guild_id, item, item)
        ) as cur:
            row = await cur.fetchone()
        if not row:
            await interaction.response.send_message("❌ 找不到這個商品。", ephemeral=True)
            return
        item_id, name = row
        await db.execute(
            "DELETE FROM shop_items WHERE guild_id = ? AND item_id = ?",
            (interaction.guild_id, item_id)
        )
        await db.commit()

    await interaction.response.send_message(f"🗑️ 已下架商品 **{name}**（不影響玩家已擁有的背包物品）。")

# --- 僅伺服器 Owner 指令 ---
@bot.tree.command(name="give", description="【僅群組擁有者】直接發放金幣（不扣自己餘額）")
@app_commands.check(is_guild_owner)
@app_commands.describe(member="目標玩家", amount="發放金額")
async def give(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 10_000_000]):
    if member.bot:
        await interaction.response.send_message("❌ 不能發放金幣給機器人。", ephemeral=True)
        return

    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, member)
        await db.execute("""
            UPDATE users SET balance = balance + ?
            WHERE guild_id = ? AND user_id = ?
        """, (amount, interaction.guild_id, member.id))
        await db.commit()

    await interaction.response.send_message(f"🎁 已發放 **{amount:,}** 金幣給 **{member.display_name}**。")

@bot.tree.command(name="take", description="【僅群組擁有者】扣除指定玩家的金幣")
@app_commands.check(is_guild_owner)
@app_commands.describe(member="目標玩家", amount="扣除金額")
async def take(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 1, 10_000_000]):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, member)
        cur = await db.execute("""
            UPDATE users SET balance = balance - ?
            WHERE guild_id = ? AND user_id = ? AND balance >= ?
        """, (amount, interaction.guild_id, member.id, amount))
        if cur.rowcount == 0:
            await db.rollback()
            await interaction.response.send_message(
                f"❌ **{member.display_name}** 的餘額不足以扣除 **{amount:,}** 金幣。",
                ephemeral=True
            )
            return
        await db.commit()

    await interaction.response.send_message(f"📉 已從 **{member.display_name}** 扣除 **{amount:,}** 金幣。")

@bot.tree.command(name="setbalance", description="【僅群組擁有者】直接設定指定玩家的金幣餘額")
@app_commands.check(is_guild_owner)
@app_commands.describe(member="目標玩家", amount="新的餘額")
async def setbalance(interaction: discord.Interaction, member: discord.Member, amount: app_commands.Range[int, 0, 100_000_000]):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("BEGIN IMMEDIATE")
        await ensure_user(db, interaction.guild_id, member)
        await db.execute("""
            UPDATE users SET balance = ?
            WHERE guild_id = ? AND user_id = ?
        """, (amount, interaction.guild_id, member.id))
        await db.commit()

    await interaction.response.send_message(f"⚙️ 已將 **{member.display_name}** 的餘額設定為 **{amount:,}** 金幣。")

class RedPacketView(discord.ui.View):
    def __init__(self, guild_id: int, total: int, quantity: int, timeout: float = 60.0):
        super().__init__(timeout=timeout)
        self.guild_id = guild_id
        self.remaining_amount = total
        self.remaining_count = quantity
        self.total = total
        self.quantity = quantity
        self.claimed_users: set[int] = set()
        self.message: discord.Message | None = None

    @discord.ui.button(label="搶紅包！", style=discord.ButtonStyle.danger, emoji="🧧")
    async def claim_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.user.id in self.claimed_users:
            await interaction.response.send_message("你已經搶過啦！一個人只可以搶一次！", ephemeral=True)
            return
        if self.remaining_count <= 0:
            await interaction.response.send_message("紅包已經搶完啦！", ephemeral=True)
            return

        if self.remaining_count == 1:
            amount = self.remaining_amount
        else:
            max_take = self.remaining_amount - (self.remaining_count - 1)
            amount = random.randint(1, max_take)

        self.remaining_amount -= amount
        self.remaining_count -= 1
        self.claimed_users.add(interaction.user.id)

        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("BEGIN IMMEDIATE")
            await ensure_user(db, self.guild_id, interaction.user)
            await db.execute("""
                UPDATE users SET balance = balance + ?
                WHERE guild_id = ? AND user_id = ?
            """, (amount, self.guild_id, interaction.user.id))
            await db.commit()

        if self.remaining_count == 0:
            button.disabled = True
            button.label = "已搶完"
            await interaction.response.edit_message(
                content=f"🧧 紅包搶完啦！\n**{interaction.user.display_name}** 搶到最後 **{amount:,}** 金幣！\n總共 {self.quantity} 個紅包，共 {self.total:,} 金幣已派晒！",
                view=self
            )
            self.stop()
        else:
            await interaction.response.send_message(
                f"🧧 **{interaction.user.display_name}** 搶到 **{amount:,}** 金幣！仲剩 {self.remaining_count} 個紅包！",
                ephemeral=False
            )

    async def on_timeout(self):
        if self.remaining_count > 0 and self.message:
            for item in self.children:
                item.disabled = True
            try:
                await self.message.edit(content=f"⌛ 紅包過期啦！剩低 {self.remaining_count} 個無人搶。", view=self)
            except discord.HTTPException:
                pass

@bot.tree.command(name="redpacket", description="【僅群組擁有者】發放限時搶紅包")
@app_commands.check(is_guild_owner)
@app_commands.describe(amount="紅包總金額（不填則隨機 80~200）", seconds="限時秒數（預設 60 秒）", quantity="紅包數量（預設 1 個）")
async def redpacket(
    interaction: discord.Interaction,
    amount: app_commands.Range[int, 1, 1_000_000] | None = None,
    seconds: app_commands.Range[int, 10, 600] = 60,
    quantity: app_commands.Range[int, 1, 20] = 1,
):
    final_amount = amount if amount is not None else random.randint(REDPACKET_DEFAULT_MIN, REDPACKET_DEFAULT_MAX)
    if quantity > final_amount:
        await interaction.response.send_message(
            f"❌ 紅包數量唔可以多過總金額！總金額 {final_amount} 最多只能分 {final_amount} 個。",
            ephemeral=True
        )
        return
    view = RedPacketView(interaction.guild_id, final_amount, quantity, timeout=float(seconds))
    await interaction.response.send_message(
        f"🧧 **限時搶紅包！** 共 **{quantity}** 個紅包，總共 **{final_amount:,}** 金幣！\n每人限搶 1 次，手快有手慢冇！（限時 {seconds} 秒）",
        view=view
    )
    view.message = await interaction.original_response()

@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        msg = "❌ 只有伺服器擁有者可以使用這個指令。"
        if interaction.response.is_done():
            await interaction.followup.send(msg, ephemeral=True)
        else:
            await interaction.response.send_message(msg, ephemeral=True)
        return
    raise error

if __name__ == "__main__":
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("請先設定環境變數 DISCORD_TOKEN")
    bot.run(token)
