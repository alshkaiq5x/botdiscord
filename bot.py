import os
import json
import asyncio
import tempfile
import edge_tts
import discord
from discord.ext import commands
from google import genai
from google.genai import types

# ================= الإعدادات من متغيرات البيئة في Railway =================
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
ADMIN_ID = int(os.getenv("ADMIN_ID", "0"))
TTS_VOICE = os.getenv("TTS_VOICE", "ar-IQ-BasselNeural")
# ========================================================================

if not DISCORD_TOKEN or not GEMINI_API_KEY or ADMIN_ID == 0:
    raise ValueError("⚠️ تأكد من إضافة DISCORD_TOKEN و GEMINI_API_KEY و ADMIN_ID في تبويب Variables على Railway.")

client_ai = genai.Client(api_key=GEMINI_API_KEY)

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
intents.guilds = True
intents.voice_states = True

bot = commands.Bot(command_prefix="!", intents=intents)


async def send_log(channel, message: str):
    """يرسل اللوك للروم الكتابي ولـ Console في Railway بنفس الوقت"""
    print(message)
    if channel:
        try:
            await channel.send(f"```text\n{message}\n```")
        except Exception as e:
            print(f"فشل إرسال اللوك للروم: {e}")


async def speak_in_voice(vc: discord.VoiceClient, text: str, log_channel=None):
    """يحول النص إلى صوت عربي، يرسله كملف صوتي + نص في الشات، ويشغله داخل الروم الصوتي"""
    if not text:
        return

    tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
    tmp_path = tmp_file.name
    tmp_file.close()

    try:
        communicate = edge_tts.Communicate(text, TTS_VOICE)
        await communicate.save(tmp_path)

        file_size = os.path.getsize(tmp_path)
        print(f"🔊 [TTS] الحجم: {file_size} بايت | النص: {text}")
        if file_size == 0:
            await send_log(log_channel, "⚠️ [TTS] الملف الصوتي فارغ!")
            return

        # إرسال النص + الملف الصوتي مباشرة داخل الشات (لضمان سماعه حتى مع تشفير DAVE)
        if log_channel:
            await log_channel.send(
                content=f"🔊 **الرد:** {text}",
                file=discord.File(tmp_path, filename="reply.mp3")
            )

        # تشغيل الصوت داخل الروم الصوتي إن كان البوت متصلاً
        if vc and vc.is_connected():
            while vc.is_playing():
                await asyncio.sleep(0.2)

            done_event = asyncio.Event()

            def after_playing(error):
                if error:
                    print(f"❌ [FFmpeg] خطأ: {error}")
                bot.loop.call_soon_threadsafe(done_event.set)

            audio_source = await discord.FFmpegOpusAudio.from_probe(
                tmp_path,
                method="fallback"
            )
            vc.play(audio_source, after=after_playing)
            await done_event.wait()

    except Exception as e:
        await send_log(log_channel, f"❌ [TTS Error] {e}")
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def build_prompt(guild: discord.Guild) -> str:
    channels_list = [f"{c.name} ({'voice' if isinstance(c, discord.VoiceChannel) else 'text'})" for c in guild.channels]
    roles_list = [r.name for r in guild.roles if r.name != "@everyone"]
    members_list = [f"{m.display_name} ({m.name})" for m in guild.members[:40]]

    return f"""
أنت مساعد ذكاء اصطناعي تدير سيرفر دسكورد. استمع للصوت (أو اقرأ النص) باللغة العربية أو اللهجة العراقية/الخليجية وحلل الأمر المطلوب.
معلومات السيرفر الحالية:
- القنوات: {', '.join(channels_list[:25])}
- الرتب: {', '.join(roles_list[:25])}
- الأعضاء: {', '.join(members_list)}

يجب أن ترد بصيغة JSON فقط بدون أي نص إضافي:
{{
    "transcript": "ما قاله أو كتبه المستخدم بالضبط",
    "action": "اسم الأمر من القائمة أدناه أو none",
    "params": {{ "معلومات الأمر" }}
}}

الأوامر المتاحة (action):
1. "create_text_channel" -> params: {{"name": "اسم-الروم"}}
2. "create_voice_channel" -> params: {{"name": "اسم الروم الصوتي"}}
3. "delete_channel" -> params: {{"name": "اسم الروم"}}
4. "create_role" -> params: {{"name": "اسم الرتبة", "color": "#ff0000"}}
5. "give_role" -> params: {{"member_name": "اسم العضو", "role_name": "اسم الرتبة"}}
6. "mute_member" -> params: {{"member_name": "اسم العضو", "mute": true}}
7. "deafen_member" -> params: {{"member_name": "اسم العضو", "deafen": true}}
8. "move_member" -> params: {{"member_name": "اسم العضو", "channel_name": "اسم الروم الصوتي الهدف"}}
9. "disconnect_member" -> params: {{"member_name": "اسم العضو"}}
10. "kick_member" -> params: {{"member_name": "اسم العضو", "reason": "السبب"}}
11. "ban_member" -> params: {{"member_name": "اسم العضو", "reason": "السبب"}}
12. "clear_messages" -> params: {{"amount": 10}}
13. "send_message" -> params: {{"channel_name": "اسم الروم", "content": "نص الرسالة"}}
14. "none" -> إذا كان الكلام عادياً وليس أمراً لإدارة السيرفر.
"""


def find_member(guild: discord.Guild, name: str):
    name = name.lower().strip()
    return discord.utils.find(
        lambda m: name in m.display_name.lower() or name in m.name.lower(),
        guild.members
    )


async def execute_action(guild: discord.Guild, log_channel, action: str, params: dict) -> str:
    try:
        if action == "create_text_channel":
            name = params.get("name", "new-channel").replace(" ", "-")
            await guild.create_text_channel(name)
            return f"تم إنشاء الروم الكتابي {name}"

        elif action == "create_voice_channel":
            name = params.get("name", "New Voice")
            await guild.create_voice_channel(name)
            return f"تم إنشاء الروم الصوتي {name}"

        elif action == "delete_channel":
            target = params.get("name", "").lower()
            channel = discord.utils.find(lambda c: target in c.name.lower(), guild.channels)
            if channel:
                cname = channel.name
                await channel.delete()
                return f"تم حذف قناة {cname}"
            return f"ما لگيت قناة باسم {target}"

        elif action == "create_role":
            name = params.get("name", "New Role")
            color_hex = params.get("color", "#3498db").lstrip("#")
            color = discord.Color(int(color_hex, 16))
            await guild.create_role(name=name, color=color)
            return f"تم إنشاء رتبة {name}"

        elif action == "give_role":
            member = find_member(guild, params.get("member_name", ""))
            r_name = params.get("role_name", "").lower()
            role = discord.utils.find(lambda r: r_name in r.name.lower(), guild.roles)
            if member and role:
                await member.add_roles(role)
                return f"تم إعطاء رتبة {role.name} للعضو {member.display_name}"
            return "ما لگيت العضو أو الرتبة المطلوبة"

        elif action == "mute_member":
            member = find_member(guild, params.get("member_name", ""))
            is_mute = bool(params.get("mute", True))
            if not member or not member.voice:
                return "العضو غير موجود أو مو داخل روم صوتي حالياً"
            await member.edit(mute=is_mute)
            return f"تم {'إعطاء ميوت إلى' if is_mute else 'فك الميوت عن'} {member.display_name}"

        elif action == "deafen_member":
            member = find_member(guild, params.get("member_name", ""))
            is_deaf = bool(params.get("deafen", True))
            if not member or not member.voice:
                return "العضو غير موجود أو مو داخل روم صوتي"
            await member.edit(deafen=is_deaf)
            return f"تم {'إعطاء ديفن إلى' if is_deaf else 'فك الديفن عن'} {member.display_name}"

        elif action == "move_member":
            member = find_member(guild, params.get("member_name", ""))
            c_name = params.get("channel_name", "").lower()
            target_ch = discord.utils.find(
                lambda c: c_name in c.name.lower() and isinstance(c, discord.VoiceChannel),
                guild.channels
            )
            if not member or not member.voice:
                return "العضو غير موجود أو مو داخل روم صوتي"
            if not target_ch:
                return f"ما لگيت روم صوتي باسم {c_name}"
            await member.move_to(target_ch)
            return f"تم نقل {member.display_name} إلى روم {target_ch.name}"

        elif action == "disconnect_member":
            member = find_member(guild, params.get("member_name", ""))
            if not member or not member.voice:
                return "العضو غير موجود أو مو داخل روم صوتي"
            await member.move_to(None)
            return f"تم فصل {member.display_name} من الروم الصوتي"

        elif action == "kick_member":
            member = find_member(guild, params.get("member_name", ""))
            reason = params.get("reason", "أمر صوتي من الإدارة")
            if member:
                await member.kick(reason=reason)
                return f"تم طرد {member.display_name} من السيرفر"
            return "ما لگيت العضو المطلوب طرده"

        elif action == "ban_member":
            member = find_member(guild, params.get("member_name", ""))
            reason = params.get("reason", "أمر صوتي من الإدارة")
            if member:
                await member.ban(reason=reason)
                return f"تم حظر {member.display_name} من السيرفر"
            return "ما لگيت العضو المطلوب حظره"

        elif action == "clear_messages":
            amount = int(params.get("amount", 10))
            deleted = await log_channel.purge(limit=amount + 1)
            return f"تم مسح {len(deleted) - 1} رسالة"

        elif action == "send_message":
            c_name = params.get("channel_name", "").lower()
            content = params.get("content", "")
            channel = discord.utils.find(
                lambda c: c_name in c.name.lower() and isinstance(c, discord.TextChannel),
                guild.channels
            )
            target_ch = channel if channel else log_channel
            await target_ch.send(content)
            return f"تم إرسال الرسالة إلى {target_ch.name}"

    except discord.Forbidden:
        return "البوت ما عنده صلاحية كافية لتنفيذ هذا الأمر"
    except Exception as e:
        await send_log(log_channel, f"❌ [Execution Error]: {e}")
        return "صار خطأ أثناء تنفيذ الأمر"
    return ""


async def handle_ai_response(message: discord.Message, response_text: str):
    data = json.loads(response_text)
    transcript = data.get("transcript", "")
    action = data.get("action", "none")
    params = data.get("params", {})

    if action != "none":
        await send_log(message.channel, f"🤖 [AI] فهمت: {transcript}\n⚙️ [الأمر]: {action} | {params}")
        reply_text = await execute_action(message.guild, message.channel, action, params)
        if reply_text:
            vc = message.guild.voice_client
            await speak_in_voice(vc, reply_text, message.channel)
    elif transcript.strip():
        await send_log(message.channel, f"💬 [كلام عادي]: {transcript}")


@bot.event
async def on_ready():
    print(f"✅ البوت شغال على Railway باسم: {bot.user}")


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # تنفيذ الأوامر التقليدية (!join, !listen, !stop)
    await bot.process_commands(message)

    # استقبال الرسائل الصوتية (Voice Messages) أو الملفات الصوتية من المالك فقط
    if message.author.id == ADMIN_ID and message.attachments:
        for att in message.attachments:
            content_type = (att.content_type or "").lower()
            is_audio = (
                content_type.startswith("audio/")
                or att.filename.lower().endswith((".ogg", ".mp3", ".wav", ".m4a", ".webm"))
            )
            if is_audio:
                await send_log(message.channel, f"🎙️ تم استلام بصمة/ملف صوتي: {att.filename}، جاري التحليل...")
                try:
                    audio_bytes = await att.read()
                    mime_type = content_type.split(";")[0] if content_type else "audio/ogg"
                    prompt = build_prompt(message.guild)

                    response = await asyncio.to_thread(
                        client_ai.models.generate_content,
                        model="gemini-3.5-flash-lite",
                        contents=[
                            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                            prompt
                        ],
                        config=types.GenerateContentConfig(
                            response_mime_type="application/json"
                        )
                    )
                    await handle_ai_response(message, response.text)
                except Exception as e:
                    await send_log(message.channel, f"❌ [AI Error]: {e}")
                break


@bot.command(aliases=["listen"])
async def join(ctx):
    """يدخل البوت الروم الصوتي للرد بالصوت (TTS)"""
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("⛔ هذا الأمر مخصص لمالك السيرفر فقط.")
    if not ctx.author.voice:
        return await ctx.send("⚠️ لازم تكون داخل روم صوتي أولاً!")

    channel = ctx.author.voice.channel

    # تجنب خطأ TimeoutError عند تكرار الأمر والبوت موجود بالفعل
    if ctx.voice_client and ctx.voice_client.channel == channel:
        return await send_log(ctx.channel, "✅ البوت موجود بالفعل داخل هذا الروم!")

    if ctx.voice_client:
        await ctx.voice_client.disconnect()

    vc = await channel.connect()
    await send_log(ctx.channel, f"🎧 دخلت روم {channel.name}! أرسل لي بصمة صوتية (Voice Message) هنا وسأنفذ وأرد عليك بالصوت.")
    await speak_in_voice(vc, "هلا بيك، أني جاهز. أرسل لي بصمة صوتية وأنفذ أمرك فوراً", ctx.channel)


@bot.command()
async def stop(ctx):
    """يخرج البوت من الروم الصوتي"""
    if ctx.author.id != ADMIN_ID:
        return
    if ctx.voice_client:
        await speak_in_voice(ctx.voice_client, "مع السلامة", ctx.channel)
        await ctx.voice_client.disconnect()
        await send_log(ctx.channel, "👋 تم الخروج من الروم الصوتي.")


if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
