const fs = require("fs");
const os = require("os");
const path = require("path");

const {
  Client,
  GatewayIntentBits,
  ChannelType,
  PermissionsBitField,
} = require("discord.js");
const {
  joinVoiceChannel,
  createAudioPlayer,
  createAudioResource,
  AudioPlayerStatus,
  EndBehaviorType,
  entersState,
  VoiceConnectionStatus,
  StreamType,
} = require("@discordjs/voice");
const prism = require("prism-media");
const sodium = require("libsodium-wrappers");
const { GoogleGenAI } = require("@google/genai");
const { MsEdgeTTS, OUTPUT_FORMAT } = require("msedge-tts");

// ================= الإعدادات من متغيرات البيئة في Railway =================
const DISCORD_TOKEN = process.env.DISCORD_TOKEN;
const GEMINI_API_KEY = process.env.GEMINI_API_KEY;
const ADMIN_ID = process.env.ADMIN_ID;
const TTS_VOICE = process.env.TTS_VOICE || "ar-IQ-BasselNeural";
// =========================================================================

if (!DISCORD_TOKEN || !GEMINI_API_KEY || !ADMIN_ID) {
  console.error("⚠️ تأكد من إضافة DISCORD_TOKEN و GEMINI_API_KEY و ADMIN_ID في Variables على Railway.");
  process.exit(1);
}

const ai = new GoogleGenAI({ apiKey: GEMINI_API_KEY });

const client = new Client({
  intents: [
    GatewayIntentBits.Guilds,
    GatewayIntentBits.GuildMembers,
    GatewayIntentBits.GuildMessages,
    GatewayIntentBits.MessageContent,
    GatewayIntentBits.GuildVoiceStates,
  ],
});

let currentConnection = null;
let currentPlayer = null;
let isSpeaking = false;
let isProcessing = false;

async function sendLog(channel, text) {
  console.log(text);
  if (channel && channel.send) {
    try {
      await channel.send(`\`\`\`text\n${text}\n\`\`\``);
    } catch (err) {
      console.error("فشل إرسال اللوك للروم:", err.message);
    }
  }
}

async function speakInVoice(connection, text, logChannel) {
  if (!connection || !text) return;
  const tmpFile = path.join(os.tmpdir(), `tts_${Date.now()}.mp3`);

  try {
    isSpeaking = true;
    const tts = new MsEdgeTTS();
    await tts.setMetadata(TTS_VOICE, OUTPUT_FORMAT.AUDIO_24KHZ_48KBITRATE_MONO_MP3);
    const { audioStream } = await tts.toStream(text);

    await new Promise((resolve, reject) => {
      const writeStream = fs.createWriteStream(tmpFile);
      audioStream.pipe(writeStream);
      writeStream.on("finish", resolve);
      writeStream.on("error", reject);
      audioStream.on("error", reject);
    });

    const stats = fs.statSync(tmpFile);
    await sendLog(logChannel, `🔊 [TTS] الحجم: ${stats.size} بايت | النص: ${text}`);
    if (stats.size === 0) return;

    if (!currentPlayer) {
      currentPlayer = createAudioPlayer();
      connection.subscribe(currentPlayer);
    }

    const ffmpegTranscoder = new prism.FFmpeg({
      args: [
        "-i", tmpFile,
        "-analyzeduration", "0",
        "-loglevel", "0",
        "-f", "s16le",
        "-ar", "48000",
        "-ac", "2",
      ],
    });

    const resource = createAudioResource(ffmpegTranscoder, {
      inputType: StreamType.Raw,
      inlineVolume: true,
    });
    resource.volume.setVolume(1.5);

    currentPlayer.play(resource);

    await new Promise((resolve) => {
      const cleanup = () => {
        currentPlayer.removeListener(AudioPlayerStatus.Idle, onIdle);
        currentPlayer.removeListener("error", onError);
      };
      const onIdle = () => { cleanup(); resolve(); };
      const onError = (err) => {
        sendLog(logChannel, `❌ [AudioPlayer Error]: ${err.message}`);
        cleanup();
        resolve();
      };
      currentPlayer.once(AudioPlayerStatus.Idle, onIdle);
      currentPlayer.once("error", onError);
    });
  } catch (err) {
    await sendLog(logChannel, `❌ [TTS Error]: ${err.message}`);
  } finally {
    isSpeaking = false;
    if (fs.existsSync(tmpFile)) fs.unlink(tmpFile, () => {});
  }
}

function pcmToWavBuffer(pcmBuffer) {
  const sampleRate = 48000;
  const numChannels = 2;
  const bitsPerSample = 16;
  const byteRate = (sampleRate * numChannels * bitsPerSample) / 8;
  const blockAlign = (numChannels * bitsPerSample) / 8;
  const dataSize = pcmBuffer.length;

  const header = Buffer.alloc(44);
  header.write("RIFF", 0);
  header.writeUInt32LE(36 + dataSize, 4);
  header.write("WAVE", 8);
  header.write("fmt ", 12);
  header.writeUInt32LE(16, 16);
  header.writeUInt16LE(1, 20);
  header.writeUInt16LE(numChannels, 22);
  header.writeUInt32LE(sampleRate, 24);
  header.writeUInt32LE(byteRate, 28);
  header.writeUInt16LE(blockAlign, 32);
  header.writeUInt16LE(bitsPerSample, 34);
  header.write("data", 36);
  header.writeUInt32LE(dataSize, 40);

  return Buffer.concat([header, pcmBuffer]);
}

function buildPrompt(guild) {
  const channels = guild.channels.cache
    .map((c) => `${c.name} (${c.type === ChannelType.GuildVoice ? "voice" : "text"})`)
    .slice(0, 50)
    .join(", ");
  const roles = guild.roles.cache
    .filter((r) => r.name !== "@everyone")
    .map((r) => r.name)
    .slice(0, 50)
    .join(", ");
  const members = guild.members.cache
    .map((m) => `${m.displayName} (${m.user.username})`)
    .slice(0, 80)
    .join(", ");

  return `
أنت نظام ذكاء اصطناعي فائق الدقة لإدارة سيرفر دسكورد بالكامل من خلال الأوامر الصوتية.
مهمتك:
1. استمع جيداً للصوت باللغة العربية الفصحى أو اللهجة العراقية/الخليجية/الإنجليزية، وافهم القصد بدقة حتى لو كان النطق سريعاً أو مختصراً.
2. طابق أسماء الأعضاء والرتب والقنوات مع القوائم الفعلية للسيرفر أدناه (اختر أقرب تطابق).
3. إذا طلب المستخدم أكثر من أمر في نفس الجملة (مثال: "سوي روم ألعاب وانقل علي إله")، أضفها كلها داخل مصفوفة "actions" بالترتيب.
4. رد بصيغة JSON فقط بدون أي نص إضافي أو علامات markdown:

معلومات السيرفر الحالية:
- اسم السيرفر: ${guild.name}
- القنوات: ${channels}
- الرتب: ${roles}
- الأعضاء: ${members}

صيغة الرد المطلوبة:
{
  "transcript": "ما قاله المستخدم بالضبط",
  "actions": [
    { "action": "اسم_الأمر", "params": { } }
  ]
}

إذا كان الكلام عادياً وليس أمراً لإدارة السيرفر، ارجع "actions": [].

الأوامر المتاحة:
1. "create_text_channel" -> {"name": "اسم-الروم"}
2. "create_voice_channel" -> {"name": "اسم الروم الصوتي"}
3. "delete_channel" -> {"name": "اسم الروم"}
4. "rename_channel" -> {"old_name": "الاسم الحالي", "new_name": "الاسم الجديد"}
5. "lock_channel" -> {"name": "اسم الروم"} (قفل الشات)
6. "unlock_channel" -> {"name": "اسم الروم"} (فتح الشات)
7. "create_role" -> {"name": "اسم الرتبة", "color": "#ff0000"}
8. "delete_role" -> {"name": "اسم الرتبة"}
9. "give_role" -> {"member_name": "اسم العضو", "role_name": "اسم الرتبة"}
10. "remove_role" -> {"member_name": "اسم العضو", "role_name": "اسم الرتبة"}
11. "set_nickname" -> {"member_name": "اسم العضو", "nickname": "اللقب الجديد"}
12. "mute_member" -> {"member_name": "اسم العضو", "mute": true}
13. "deafen_member" -> {"member_name": "اسم العضو", "deafen": true}
14. "timeout_member" -> {"member_name": "اسم العضو", "minutes": 10, "reason": "السبب"}
15. "move_member" -> {"member_name": "اسم العضو", "channel_name": "اسم الروم الصوتي الهدف"}
16. "disconnect_member" -> {"member_name": "اسم العضو"}
17. "mute_all" -> {} (ميوت لكل اللي بالروم الصوتي الحالي)
18. "unmute_all" -> {} (فك الميوت عن الكل بالروم الصوتي الحالي)
19. "kick_member" -> {"member_name": "اسم العضو", "reason": "السبب"}
20. "ban_member" -> {"member_name": "اسم العضو", "reason": "السبب"}
21. "clear_messages" -> {"amount": 10}
22. "send_message" -> {"channel_name": "اسم الروم", "content": "نص الرسالة"}
23. "rename_server" -> {"name": "الاسم الجديد للسيرفر"}
`;
}

function findMember(guild, name) {
  const target = (name || "").toLowerCase().trim();
  if (!target) return null;
  return (
    guild.members.cache.find(
      (m) =>
        m.displayName.toLowerCase() === target ||
        m.user.username.toLowerCase() === target
    ) ||
    guild.members.cache.find(
      (m) =>
        m.displayName.toLowerCase().includes(target) ||
        m.user.username.toLowerCase().includes(target)
    )
  );
}

function findChannel(guild, name, type = null) {
  const target = (name || "").toLowerCase().trim();
  if (!target) return null;
  const list = type ? guild.channels.cache.filter((c) => c.type === type) : guild.channels.cache;
  return (
    list.find((c) => c.name.toLowerCase() === target) ||
    list.find((c) => c.name.toLowerCase().includes(target))
  );
}

function findRole(guild, name) {
  const target = (name || "").toLowerCase().trim();
  if (!target) return null;
  return (
    guild.roles.cache.find((r) => r.name.toLowerCase() === target) ||
    guild.roles.cache.find((r) => r.name.toLowerCase().includes(target))
  );
}

async function executeAction(guild, logChannel, action, params = {}) {
  try {
    switch (action) {
      case "create_text_channel": {
        const name = (params.name || "new-channel").replace(/\s+/g, "-");
        await guild.channels.create({ name, type: ChannelType.GuildText });
        return `تم إنشاء الروم الكتابي ${name}`;
      }
      case "create_voice_channel": {
        const name = params.name || "New Voice";
        await guild.channels.create({ name, type: ChannelType.GuildVoice });
        return `تم إنشاء الروم الصوتي ${name}`;
      }
      case "delete_channel": {
        const ch = findChannel(guild, params.name);
        if (!ch) return `ما لگيت قناة باسم ${params.name}`;
        const cname = ch.name;
        await ch.delete();
        return `تم حذف قناة ${cname}`;
      }
      case "rename_channel": {
        const ch = findChannel(guild, params.old_name);
        if (!ch) return `ما لگيت قناة باسم ${params.old_name}`;
        await ch.setName(params.new_name);
        return `تم تغيير اسم القناة إلى ${params.new_name}`;
      }
      case "lock_channel": {
        const ch = findChannel(guild, params.name) || logChannel;
        await ch.permissionOverwrites.edit(guild.roles.everyone, {
          [PermissionsBitField.Flags.SendMessages]: false,
        });
        return `تم قفل روم ${ch.name}`;
      }
      case "unlock_channel": {
        const ch = findChannel(guild, params.name) || logChannel;
        await ch.permissionOverwrites.edit(guild.roles.everyone, {
          [PermissionsBitField.Flags.SendMessages]: true,
        });
        return `تم فتح روم ${ch.name}`;
      }
      case "create_role": {
        const name = params.name || "New Role";
        await guild.roles.create({ name, color: params.color || "#3498db" });
        return `تم إنشاء رتبة ${name}`;
      }
      case "delete_role": {
        const role = findRole(guild, params.name);
        if (!role) return `ما لگيت رتبة باسم ${params.name}`;
        const rname = role.name;
        await role.delete();
        return `تم حذف رتبة ${rname}`;
      }
      case "give_role": {
        const member = findMember(guild, params.member_name);
        const role = findRole(guild, params.role_name);
        if (!member || !role) return "ما لگيت العضو أو الرتبة المطلوبة";
        await member.roles.add(role);
        return `تم إعطاء رتبة ${role.name} للعضو ${member.displayName}`;
      }
      case "remove_role": {
        const member = findMember(guild, params.member_name);
        const role = findRole(guild, params.role_name);
        if (!member || !role) return "ما لگيت العضو أو الرتبة المطلوبة";
        await member.roles.remove(role);
        return `تم سحب رتبة ${role.name} من ${member.displayName}`;
      }
      case "set_nickname": {
        const member = findMember(guild, params.member_name);
        if (!member) return `ما لگيت عضو باسم ${params.member_name}`;
        await member.setNickname(params.nickname || null);
        return `تم تغيير اسم ${member.user.username} إلى ${params.nickname}`;
      }
      case "mute_member": {
        const member = findMember(guild, params.member_name);
        const mute = params.mute !== false;
        if (!member || !member.voice.channel) return "العضو غير موجود أو مو داخل روم صوتي";
        await member.voice.setMute(mute);
        return `تم ${mute ? "إعطاء ميوت إلى" : "فك الميوت عن"} ${member.displayName}`;
      }
      case "deafen_member": {
        const member = findMember(guild, params.member_name);
        const deaf = params.deafen !== false;
        if (!member || !member.voice.channel) return "العضو غير موجود أو مو داخل روم صوتي";
        await member.voice.setDeaf(deaf);
        return `تم ${deaf ? "إعطاء ديفن إلى" : "فك الديفن عن"} ${member.displayName}`;
      }
      case "timeout_member": {
        const member = findMember(guild, params.member_name);
        if (!member) return `ما لگيت عضو باسم ${params.member_name}`;
        const mins = parseInt(params.minutes || 10, 10);
        await member.timeout(mins * 60 * 1000, params.reason || "أمر صوتي من الإدارة");
        return `تم إعطاء تايم آوت إلى ${member.displayName} لمدة ${mins} دقيقة`;
      }
      case "move_member": {
        const member = findMember(guild, params.member_name);
        const targetCh = findChannel(guild, params.channel_name, ChannelType.GuildVoice);
        if (!member || !member.voice.channel) return "العضو غير موجود أو مو داخل روم صوتي";
        if (!targetCh) return `ما لگيت روم صوتي باسم ${params.channel_name}`;
        await member.voice.setChannel(targetCh);
        return `تم نقل ${member.displayName} إلى روم ${targetCh.name}`;
      }
      case "disconnect_member": {
        const member = findMember(guild, params.member_name);
        if (!member || !member.voice.channel) return "العضو غير موجود أو مو داخل روم صوتي";
        await member.voice.disconnect();
        return `تم فصل ${member.displayName} من الروم الصوتي`;
      }
      case "mute_all":
      case "unmute_all": {
        const mute = action === "mute_all";
        const vcId = currentConnection?.joinConfig?.channelId;
        const vc = vcId ? guild.channels.cache.get(vcId) : null;
        if (!vc) return "البوت مو داخل روم صوتي";
        for (const [, m] of vc.members) {
          if (m.id !== ADMIN_ID && m.id !== client.user.id) {
            await m.voice.setMute(mute).catch(() => {});
          }
        }
        return mute ? "تم إعطاء ميوت لجميع اللي بالروم" : "تم فك الميوت عن الكل بالروم";
      }
      case "kick_member": {
        const member = findMember(guild, params.member_name);
        if (!member) return "ما لگيت العضو المطلوب طرده";
        await member.kick(params.reason || "أمر صوتي من الإدارة");
        return `تم طرد ${member.displayName} من السيرفر`;
      }
      case "ban_member": {
        const member = findMember(guild, params.member_name);
        if (!member) return "ما لگيت العضو المطلوب حظره";
        await member.ban({ reason: params.reason || "أمر صوتي من الإدارة" });
        return `تم حظر ${member.displayName} من السيرفر`;
      }
      case "clear_messages": {
        const amount = Math.min(Math.max(parseInt(params.amount || 10, 10), 1), 100);
        const deleted = await logChannel.bulkDelete(amount, true);
        return `تم مسح ${deleted.size} رسالة`;
      }
      case "send_message": {
        const ch = findChannel(guild, params.channel_name, ChannelType.GuildText) || logChannel;
        await ch.send(params.content || "");
        return `تم إرسال الرسالة إلى ${ch.name}`;
      }
      case "rename_server": {
        if (!params.name) return "ما حددت الاسم الجديد";
        await guild.setName(params.name);
        return `تم تغيير اسم السيرفر إلى ${params.name}`;
      }
      default:
        return "";
    }
  } catch (err) {
    await sendLog(logChannel, `❌ [Execution Error]: ${err.message}`);
    return "صار خطأ أثناء تنفيذ الأمر أو الصلاحية غير كافية";
  }
}

async function processVoiceAudio(guild, logChannel, connection, wavBuffer) {
  try {
    const prompt = buildPrompt(guild);
    const response = await ai.models.generateContent({
      model: "gemini-3.5-flash-lite",
      contents: [
        {
          inlineData: {
            mimeType: "audio/wav",
            data: wavBuffer.toString("base64"),
          },
        },
        { text: prompt },
      ],
      config: {
        responseMimeType: "application/json",
      },
    });

    const data = JSON.parse(response.text);
    const transcript = data.transcript || "";
    const actions = Array.isArray(data.actions) ? data.actions : [];

    if (actions.length > 0) {
      await sendLog(logChannel, `🤖 [AI] سمعت: ${transcript}\n⚙️ [الأوامر]: ${JSON.stringify(actions)}`);
      const replies = [];
      for (const item of actions) {
        const res = await executeAction(guild, logChannel, item.action, item.params || {});
        if (res) replies.push(res);
      }
      if (replies.length > 0) {
        await speakInVoice(connection, replies.join("، و"), logChannel);
      }
    } else if (transcript.trim()) {
      await sendLog(logChannel, `💬 [كلام عادي]: ${transcript}`);
    } else {
      await sendLog(logChannel, "ℹ️ [AI] لم يتم سماع كلام واضح في المقطع.");
    }
  } catch (err) {
    await sendLog(logChannel, `❌ [AI Error]: ${err.message}`);
  }
}

function startListening(connection, guild, logChannel) {
  const receiver = connection.receiver;

  receiver.speaking.on("start", (userId) => {
    if (userId !== ADMIN_ID || isSpeaking || isProcessing) return;

    const opusStream = receiver.subscribe(userId, {
      end: {
        behavior: EndBehaviorType.AfterSilence,
        duration: 1400,
      },
    });

    const decoder = new prism.opus.Decoder({
      frameSize: 960,
      channels: 2,
      rate: 48000,
    });

    const chunks = [];
    opusStream.pipe(decoder);
    decoder.on("data", (chunk) => chunks.push(chunk));

    decoder.on("end", async () => {
      if (isSpeaking || isProcessing) return;
      const pcmBuffer = Buffer.concat(chunks);
      if (pcmBuffer.length < 48000 * 2 * 2 * 0.7) return;

      isProcessing = true;
      await sendLog(logChannel, `🎙️ [استماع] تم التقاط صوت (${pcmBuffer.length} بايت)، جاري التحليل...`);
      const wavBuffer = pcmToWavBuffer(pcmBuffer);
      await processVoiceAudio(guild, logChannel, connection, wavBuffer);
      isProcessing = false;
    });

    opusStream.on("error", () => {});
    decoder.on("error", () => {});
  });
}

client.once("ready", async () => {
  await sodium.ready;
  console.log(`✅ البوت شغال على Railway باسم: ${client.user.tag}`);
});

client.on("messageCreate", async (message) => {
  if (message.author.bot) return;
  const content = message.content.trim().toLowerCase();

  if (content === "!listen" || content === "!join") {
    if (message.author.id !== ADMIN_ID) {
      return message.reply("⛔ هذا الأمر مخصص لمالك السيرفر فقط.");
    }
    const voiceChannel = message.member?.voice?.channel;
    if (!voiceChannel) {
      return message.reply("⚠️ لازم تكون داخل روم صوتي أولاً!");
    }

    try {
      if (currentConnection) {
        currentConnection.destroy();
        currentPlayer = null;
      }

      currentConnection = joinVoiceChannel({
        channelId: voiceChannel.id,
        guildId: message.guild.id,
        adapterCreator: message.guild.voiceAdapterCreator,
        selfDeaf: false,
        selfMute: false,
        daveEncryption: true,
      });

      await entersState(currentConnection, VoiceConnectionStatus.Ready, 20000);
      await sendLog(message.channel, `🎧 دخلت روم ${voiceChannel.name} وبدأت الاستماع الدقيق لجميع الأوامر!`);

      startListening(currentConnection, message.guild, message.channel);
      await speakInVoice(currentConnection, "هلا بيك، أني جاهز وأسمع جميع أوامرك بدقة", message.channel);
    } catch (err) {
      await sendLog(message.channel, `❌ [Voice Error]: ${err.message}`);
    }
  } else if (content === "!stop") {
    if (message.author.id !== ADMIN_ID) return;
    if (currentConnection) {
      await speakInVoice(currentConnection, "مع السلامة", message.channel);
      currentConnection.destroy();
      currentConnection = null;
      currentPlayer = null;
      await sendLog(message.channel, "👋 تم إيقاف الاستماع والخروج.");
    }
  }
});

client.login(DISCORD_TOKEN);
