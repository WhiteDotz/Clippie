// index.js
const {
    default: makeWASocket,
    useMultiFileAuthState,
    DisconnectReason,
    downloadMediaMessage,
} = require('@whiskeysockets/baileys');
const express = require('express');
const axios = require('axios');
const fs = require('fs');
const path = require('path');

const PYTHON_URL = process.env.WA_PYTHON_URL || 'http://127.0.0.1:5001';
const FILES_DIR = path.join(__dirname, 'files');
const AUTH_DIR = path.join(process.env.HOME, '.wa-auth');

fs.mkdirSync(FILES_DIR, { recursive: true });
fs.mkdirSync(AUTH_DIR, { recursive: true, mode: 0o700 });
fs.chmodSync(AUTH_DIR, 0o700);

let sock;
// /health used to answer {ok:true} unconditionally: after a loggedOut the bridge
// keeps the port open but can neither send nor receive, so every check was green
// while the print shop was silently dead. Track the real connection state.
let waState = 'connecting';   // connecting | open | closed | logged_out
const app = express();
app.use(express.json());

async function connectToWA() {
    const { state, saveCreds } = await useMultiFileAuthState(AUTH_DIR);
    sock = makeWASocket({ auth: state, logger: require('pino')({ level: 'silent' }) });

    sock.ev.on('creds.update', saveCreds);

    sock.ev.on('connection.update', (update) => {
        const { connection, lastDisconnect, qr } = update;
        console.log('[wa-bridge] connection.update:', JSON.stringify({ connection, hasQR: !!qr, errCode: lastDisconnect?.error?.output?.statusCode }));
        if (qr) {
            const qrFile = '/tmp/wa-qr.txt';
            require('qrcode-terminal').generate(qr, { small: true }, (qrStr) => {
                require('fs').writeFileSync(qrFile, qrStr + '\n[wa-bridge] Escanea con WhatsApp > Dispositivos vinculados\n');
                console.log(`[wa-bridge] QR guardado en ${qrFile} — ejecuta: cat ${qrFile}`);
            });
        }
        if (connection === 'close') {
            const shouldReconnect =
                lastDisconnect?.error?.output?.statusCode !== DisconnectReason.loggedOut;
            waState = shouldReconnect ? 'closed' : 'logged_out';
            console.log('[wa-bridge] Connection closed. Reconnecting:', shouldReconnect);
            if (shouldReconnect) setTimeout(connectToWA, 5000);
            else console.error('[wa-bridge] Logged out: re-pair by scanning the QR again.');
        } else if (connection === 'open') {
            waState = 'open';
            console.log('[wa-bridge] WhatsApp connected');
        }
    });

    sock.ev.on('messages.upsert', async ({ messages, type }) => {
        if (type !== 'notify') return;
        for (const msg of messages) {
            if (msg.key.fromMe) continue;
            const jid = msg.key.remoteJid;
            if (!jid || jid.endsWith('@g.us') || jid === 'status@broadcast') continue; // skip groups y status

            const phone = jid.replace('@s.whatsapp.net', '');
            const body = msg.message?.conversation ||
                         msg.message?.extendedTextMessage?.text || '';

            let mediaPath = null;
            const mediaTypes = ['imageMessage', 'documentMessage'];
            for (const mtype of mediaTypes) {
                if (msg.message?.[mtype]) {
                    const dir = path.join(FILES_DIR, `incoming_${Date.now()}`);
                    fs.mkdirSync(dir, { recursive: true });
                    const origName = msg.message[mtype].fileName || `file.${mtype.replace('Message','')}`;
                    mediaPath = path.join(dir, origName.replace(/[^\w\-_.]/g, '_'));
                    try {
                        const buffer = await downloadMediaMessage(msg, 'buffer', {});
                        fs.writeFileSync(mediaPath, buffer);
                    } catch (e) {
                        console.error('[wa-bridge] Media download error:', e.message);
                        mediaPath = null;
                    }
                    break;
                }
            }

            try {
                await axios.post(`${PYTHON_URL}/wa/incoming`, {
                    from: phone,
                    body,
                    media_path: mediaPath,
                    timestamp: msg.messageTimestamp,
                }, { timeout: 10000 });
            } catch (e) {
                console.error('[wa-bridge] Error posting to Python:', e.message);
            }
        }
    });
}

app.post('/send', async (req, res) => {
    const { to, message } = req.body;
    if (!to || !message) return res.status(400).json({ error: 'to and message required' });
    // `to` puede venir como número simple ("5215...") o como JID completo
    // (ej. "123...@lid" — esquema nuevo de WhatsApp para contactos sin
    // número guardado). Si ya trae dominio, no reanexar @s.whatsapp.net.
    const jid = to.includes('@') ? to : `${to}@s.whatsapp.net`;
    try {
        await sock.sendMessage(jid, { text: message });
        res.json({ ok: true });
    } catch (e) {
        console.error('[wa-bridge] Error enviando a', jid, ':', e.message);
        res.status(500).json({ error: e.message });
    }
});

app.get('/health', (req, res) => {
    const ok = waState === 'open';
    res.status(ok ? 200 : 503).json({ ok, wa: waState });
});

const PORT = parseInt(process.env.WA_BRIDGE_PORT || '3010');
app.listen(PORT, '127.0.0.1', () => {
    console.log(`[wa-bridge] REST API listening on :${PORT}`);
    connectToWA();
});
