/**
 * Konfigurasi backend statis (opsional).
 *
 * Cara termudah di Vercel: isi environment variable
 *   SMARTROOM_API_BASE=https://xxxx.trycloudflare.com
 * lalu Redeploy. Frontend akan menemukan URL itu otomatis lewat /api/config.
 *
 * Alternatif tanpa environment variable: isi URL di bawah ini lalu deploy
 * ulang. Kosongkan bila dashboard dibuka langsung dari Raspberry Pi.
 */
window.SMARTROOM_API_BASE = 'https://bids-active-rss-collectible.trycloudflare.com';
