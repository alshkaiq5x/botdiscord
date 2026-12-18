import os
import json
import time
import wave
import io
import asyncio
import tempfile
import logging
import edge_tts
import discord
from discord.ext import commands, voice_recv
import discord.ext.voice_recv.opus as _vr_opus
from google import genai
from google.genai import types

# ================= تنظيف الـ Logs من الرسائل المزعجة =================
logging.getLogger("discord.ext.voice_recv.gateway").setLevel(logging.WARNING)
logging.getLogger("discord.ext.voice_recv.reader").setLevel(logging.WARNING)

# ================= إصلاح خطأ OpusError: corrupted stream =================
_original_decode_packet = _vr_opus.PacketDecoder._decode_packet

def _safe_decode_packet(self, packet):
    try:
        return _original_decode_packet(self, packet)
    except Exception:
        return packet, b""

_vr_opus.PacketDecoder._decode_packet = _safe_decode_packet
# =========================================================================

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


async def speak_in_voice(vc: voice_recv.VoiceRecvClient, text: str, log_channel=None):
    """يحول النص إلى صوت عربي ويشغله داخل الروم الصوتي باستخدام Opus مباشرة"""
    if not vc or not vc.is_connected() or not text:
        return

    tmp_file = tempfile.NamedTemporaryFile(delete=False, suffix=".mp3")
    tmp_path = tmp_file.name
    tmp_file.close()

    try:
        communicate = edge_tts.Communicate(text, TTS_VOICE)
        await communicate.save(tmp_path)

        file_size = os.path.getsize(tmp_path)
        await send_log(log_channel, f"🔊 [TTS] الحجم: {file_size} بايت | الصوت: {TTS_VOICE} | النص: {text}")
        if file_size == 0:
            await send_log(log_channel, "⚠️ [TTS] الملف الصوتي فارغ! جرب تغيير TTS_VOICE في Variables.")
            return

        while vc.is_playing():
            await asyncio.sleep(0.2)

        done_event = asyncio.Event()

        def after_playing(error):
            if error:
                asyncio.run_coroutine_threadsafe(
                    send_log(log_channel, f"❌ [FFmpeg] خطأ في تشغيل الصوت: {error}"),
                    bot.loop
                )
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


class VoiceCommandSink(voice_recv.AudioSink):
    def __init__(self, loop, guild: discord.Guild, log_channel, vc: voice_recv.VoiceRecvClient):
        super().__init__()
        self.loop = loop
        self.guild = guild
        self.log_channel = log_channel
        self.vc = vc
        self.audio_buffer = bytearray()
        self.last_packet_time = time.time()
        self.is_recording = False
        self.processing = False
        self.loop.create_task(self.monitor_silence())

    def wants_opus(self) -> bool:
        return False

    def write(self, user, data: voice_recv.VoiceData):
        if user is None or user.id != ADMIN_ID or self.processing or self.vc.is_playing():
            return
        if not data.pcm:
            return
        self.audio_buffer.extend(data.pcm)
        self.last_packet_time = time.time()
        self.is_recording = True

    def cleanup(self):
        pass

    async def monitor_silence(self):
        while True:
            await asyncio.sleep(0.5)
            if not self.vc.is_connected():
                break
            if self.is_recording and not self.processing:
                if time.time() - self.last_packet_time > 1.4:
                    buf_len = len(self.audio_buffer)
                    # تجاهل الضوضاء القصيرة أقل من 1.2 ثانية
                    if buf_len > 48000 * 2 * 2 * 1.2:
                        self.processing = True
                        raw_pcm = bytes(self.audio_buffer)
                        self.audio_buffer.clear()
                        self.is_recording = False
                        await send_log(self.log_channel, f"🎙️ [استماع] تم التقاط صوت ({buf_len} بايت)، جاري التحليل...")
                        await self.process_audio(raw_pcm)
                        self.processing = False
                    else:
                        self.audio_buffer.clear()
                        self.is_recording = False

    def pcm_to_wav(self, pcm_data: bytes) -> bytes:
        wav_io = io.BytesIO()
        with wave.open(wav_io, 'wb') as wf:
            wf.setnchannels(2)
            wf.setsampwidth(2)
            wf.setframerate(48000)
            wf.writeframes(pcm_data)
        return wav_io.getvalue()

    async def process_audio(self, raw_pcm: bytes):
        wav_bytes = self.pcm_to_wav(raw_pcm)

        # إرسال ملف الصوت المسجل للشات للتأكد من جودته
        try:
            await self.log_channel.send(
                content="🎧 **ملف الصوت المسجل (للتشخيص):**",
                file=discord.File(io.BytesIO(wav_bytes), filename="debug_voice.wav")
            )
        except Exception as e:
            print(f"فشل إرسال ملف debug_voice.wav: {e}")

        channels_list = [f"{c.name} ({'voice' if isinstance(c, discord.VoiceChannel) else 'text'})" for c in self.guild.channels]
        roles_list = [r.name for r in self.guild.roles if r.name != "@everyone"]
        members_list = [f"{m.display_name} ({m.name})" for m in self.guild.members[:40]]

        prompt = f"""
أنت مساعد ذكاء اصطناعي تدير سيرفر دسكورد. استمع للصوت باللغة العربية (أو اللهجة العراقية/الخليجية) وحلل الأمر المطلوب.
معلومات السيرفر الحالية:
- القنوات: {', '.join(channels_list[:25])}
- الرتب: {', '.join(roles_list[:25])}
- الأعضاء: {', '.join(members_list)}

يجب أن ترد بصيغة JSON فقط بدون أي نص إضافي:
{{
    "transcript": "ما قاله المستخدم بالضبط",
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
        try:
            response = await asyncio.to_thread(
                client_ai.models.generate_content,
                model="gemini-3.5-flash-lite",
                contents=[
                    types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                    prompt
                ],
                config=types.GenerateContentConfig(
                    response_mime_type="application/json"
                )
            )

            data = json.loads(response.text)
            transcript = data.get("transcript", "")
            action = data.get("action", "none")
            params = data.get("params", {})

            if action != "none":
                await send_log(self.log_channel, f"🤖 [AI] سمعت: {transcript}\n⚙️ [الأمر]: {action} | {params}")
                reply_text = await self.execute_action(action, params)
                if reply_text:
                    await speak_in_voice(self.vc, reply_text, self.log_channel)
            elif transcript.strip():
                await send_log(self.log_channel, f"💬 [كلام عادي]: {transcript}")
            else:
                await send_log(self.log_channel, "ℹ️ [AI] لم يتم سماع كلام واضح في المقطع.")

        except Exception as e:
            await send_log(self.log_channel, f"❌ [AI Error] خطأ في تحليل الصوت: {e}")

    def find_member(self, name: str):
        name = name.lower().strip()
        return discord.utils.find(
            lambda m: name in m.display_name.lower() or name in m.name.lower(),
            self.guild.members
        )

    async def execute_action(self, action: str, params: dict) -> str:
        try:
            if action == "create_text_channel":
                name = params.get("name", "new-channel").replace(" ", "-")
                await self.guild.create_text_channel(name)
                return f"تم إنشاء الروم الكتابي {name}"

            elif action == "create_voice_channel":
                name = params.get("name", "New Voice")
                await self.guild.create_voice_channel(name)
                return f"تم إنشاء الروم الصوتي {name}"

            elif action == "delete_channel":
                target = params.get("name", "").lower()
                channel = discord.utils.find(lambda c: target in c.name.lower(), self.guild.channels)
                if channel:
                    cname = channel.name
                    await channel.delete()
                    return f"تم حذف قناة {cname}"
                return f"ما لگيت قناة باسم {target}"

            elif action == "create_role":
                name = params.get("name", "New Role")
                color_hex = params.get("color", "#3498db").lstrip("#")
                color = discord.Color(int(color_hex, 16))
                await self.guild.create_role(name=name, color=color)
                return f"تم إنشاء رتبة {name}"

            elif action == "give_role":
                member = self.find_member(params.get("member_name", ""))
                r_name = params.get("role_name", "").lower()
                role = discord.utils.find(lambda r: r_name in r.name.lower(), self.guild.roles)
                if member and role:
                    await member.add_roles(role)
                    return f"تم إعطاء رتبة {role.name} للعضو {member.display_name}"
                return "ما لگيت العضو أو الرتبة المطلوبة"

            elif action == "mute_member":
                member = self.find_member(params.get("member_name", ""))
                is_mute = bool(params.get("mute", True))
                if not member or not member.voice:
                    return "العضو غير موجود أو مو داخل روم صوتي حالياً"
                await member.edit(mute=is_mute)
                return f"تم {'إعطاء ميوت إلى' if is_mute else 'فك الميوت عن'} {member.display_name}"

            elif action == "deafen_member":
                member = self.find_member(params.get("member_name", ""))
                is_deaf = bool(params.get("deafen", True))
                if not member or not member.voice:
                    return "العضو غير موجود أو مو داخل روم صوتي"
                await member.edit(deafen=is_deaf)
                return f"تم {'إعطاء ديفن إلى' if is_deaf else 'فك الديفن عن'} {member.display_name}"

            elif action == "move_member":
                member = self.find_member(params.get("member_name", ""))
                c_name = params.get("channel_name", "").lower()
                target_ch = discord.utils.find(
                    lambda c: c_name in c.name.lower() and isinstance(c, discord.VoiceChannel),
                    self.guild.channels
                )
                if not member or not member.voice:
                    return "العضو غير موجود أو مو داخل روم صوتي"
                if not target_ch:
                    return f"ما لگيت روم صوتي باسم {c_name}"
                await member.move_to(target_ch)
                return f"تم نقل {member.display_name} إلى روم {target_ch.name}"

            elif action == "disconnect_member":
                member = self.find_member(params.get("member_name", ""))
                if not member or not member.voice:
                    return "العضو غير موجود أو مو داخل روم صوتي"
                await member.move_to(None)
                return f"تم فصل {member.display_name} من الروم الصوتي"

            elif action == "kick_member":
                member = self.find_member(params.get("member_name", ""))
                reason = params.get("reason", "أمر صوتي من الإدارة")
                if member:
                    await member.kick(reason=reason)
                    return f"تم طرد {member.display_name} من السيرفر"
                return "ما لگيت العضو المطلوب طرده"

            elif action == "ban_member":
                member = self.find_member(params.get("member_name", ""))
                reason = params.get("reason", "أمر صوتي من الإدارة")
                if member:
                    await member.ban(reason=reason)
                    return f"تم حظر {member.display_name} من السيرفر"
                return "ما لگيت العضو المطلوب حظره"

            elif action == "clear_messages":
                amount = int(params.get("amount", 10))
                deleted = await self.log_channel.purge(limit=amount + 1)
                return f"تم مسح {len(deleted) - 1} رسالة"

            elif action == "send_message":
                c_name = params.get("channel_name", "").lower()
                content = params.get("content", "")
                channel = discord.utils.find(
                    lambda c: c_name in c.name.lower() and isinstance(c, discord.TextChannel),
                    self.guild.channels
                )
                target_ch = channel if channel else self.log_channel
                await target_ch.send(content)
                return f"تم إرسال الرسالة إلى {target_ch.name}"

        except discord.Forbidden:
            return "البوت ما عنده صلاحية كافية لتنفيذ هذا الأمر"
        except Exception as e:
            await send_log(self.log_channel, f"❌ [Execution Error]: {e}")
            return "صار خطأ أثناء تنفيذ الأمر"
        return ""


@bot.event
async def on_ready():
    print(f"✅ البوت شغال على Railway باسم: {bot.user}")

@bot.command()
async def listen(ctx):
    if ctx.author.id != ADMIN_ID:
        return await ctx.send("⛔ هذا الأمر مخصص لمالك السيرفر فقط.")
    if not ctx.author.voice:
        return await ctx.send("⚠️ لازم تكون داخل روم صوتي أولاً!")

    channel = ctx.author.voice.channel
    if ctx.voice_client:
        await ctx.voice_client.disconnect()

    vc = await channel.connect(cls=voice_recv.VoiceRecvClient)
    log_channel = channel if hasattr(channel, "send") else ctx.channel

    sink = VoiceCommandSink(bot.loop, ctx.guild, log_channel, vc)
    vc.listen(sink)
    await send_log(log_channel, f"🎧 دخلت روم {channel.name} وبدأت أستمع وأرسل اللوك هنا.")
    await speak_in_voice(vc, "هلا بيك، أني جاهز وأسمع أوامرك", log_channel)

@bot.command()
async def stop(ctx):
    if ctx.author.id != ADMIN_ID:
        return
    if ctx.voice_client:
        log_channel = ctx.voice_client.channel if hasattr(ctx.voice_client.channel, "send") else ctx.channel
        await speak_in_voice(ctx.voice_client, "مع السلامة", log_channel)
        ctx.voice_client.stop_listening()
        await ctx.voice_client.disconnect()
        await send_log(log_channel, "👋 تم إيقاف الاستماع والخروج.")

if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
