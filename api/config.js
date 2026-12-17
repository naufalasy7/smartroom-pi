/**
 * Auto-discovery backend untuk dashboard statis di Vercel.
 *
 * Frontend akan memanggil /api/config saat dibuka dari domain Vercel.
 * Isi environment variable SMARTROOM_API_BASE di dashboard Vercel
 * (Project -> Settings -> Environment Variables) dengan URL publik
 * backend Raspberry Pi, misalnya:
 *
 *   SMARTROOM_API_BASE=https://xxxx.trycloudflare.com
 *
 * Setelah mengubah environment variable, lakukan Redeploy agar fungsi ini
 * membaca nilai terbaru. Tanpa environment variable, endpoint mengembalikan
 * string kosong dan frontend tetap memakai URL yang disimpan di browser
 * atau meminta URL backend lewat tombol "Server Backend".
 */
module.exports = (req, res) => {
  if (req.method !== 'GET' && req.method !== 'HEAD') {
    res.setHeader('Allow', 'GET, HEAD');
    return res.status(405).json({ detail: 'Method Not Allowed' });
  }

  const raw = process.env.SMARTROOM_API_BASE || process.env.SMARTROOM_BACKEND_URL || '';
  const backend = String(raw).trim().replace(/\/+$/, '');

  res.setHeader('Cache-Control', 'no-store, no-cache, must-revalidate');
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.status(200).json({
    app: 'smartroom-pi',
    backend,
    api_base: backend,
    configured: Boolean(backend),
    source: 'vercel',
    note: backend
      ? 'URL backend Raspberry Pi dibaca dari environment Vercel.'
      : 'Set SMARTROOM_API_BASE di Vercel, atau isi URL backend lewat tombol Server Backend.',
  });
};
