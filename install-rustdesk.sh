
#!/usr/bin/env bash
set -Eeuo pipefail

# ==========================================
# RustDesk Automatic Installer - Raspberry Pi OS
# ==========================================

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

info() { echo -e "${GREEN}[INFO]${NC} $1"; }
warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
error() { echo -e "${RED}[ERROR]${NC} $1"; exit 1; }

if [[ $EUID -ne 0 ]]; then
    error "Jalankan menggunakan sudo: sudo bash install-rustdesk.sh"
fi

REAL_USER="${SUDO_USER:-}"
ARCH="$(uname -m)"

echo "======================================"
echo "  RUSTDESK RASPBERRY PI INSTALLER"
echo "======================================"

info "Arsitektur: $ARCH"

case "$ARCH" in
    aarch64|arm64)
        PACKAGE_ARCH="aarch64"
        ;;
    armv7l|armv7)
        PACKAGE_ARCH="armv7"
        ;;
    *)
        error "Arsitektur belum didukung oleh script ini: $ARCH"
        ;;
esac

if ! grep -qi "raspbian\|debian" /etc/os-release; then
    warn "OS bukan Raspberry Pi OS/Debian yang terdeteksi."
fi

info "Update package list..."
apt-get update

info "Install dependencies..."
apt-get install -y curl jq ca-certificates

info "Mengambil release stabil RustDesk..."

API="https://api.github.com/repos/rustdesk/rustdesk/releases/latest"

RELEASE="$(curl -fsSL "$API")" || error "Gagal mengambil informasi release."

VERSION="$(echo "$RELEASE" | jq -r '.tag_name')"

if [[ -z "$VERSION" || "$VERSION" == "null" ]]; then
    error "Versi RustDesk tidak ditemukan."
fi

info "Versi tersedia: $VERSION"

DOWNLOAD_URL="$(
    echo "$RELEASE" | jq -r --arg arch "$PACKAGE_ARCH" '
      [.assets[]
       | select(.name | endswith(".deb"))
       | select(
           if $arch == "aarch64" then
             (.name | test("aarch64|arm64"; "i"))
           else
             (.name | test("armv7|armhf"; "i"))
           end
         )
      ][0].browser_download_url // empty
    '
)"

if [[ -z "$DOWNLOAD_URL" ]]; then
    error "Paket DEB $PACKAGE_ARCH tidak ditemukan pada release $VERSION."
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "$TMP_DIR"' EXIT

DEB_FILE="$TMP_DIR/rustdesk.deb"

info "Download RustDesk..."
curl -fL "$DOWNLOAD_URL" -o "$DEB_FILE"

info "Install RustDesk..."
apt-get install -y "$DEB_FILE"

info "Mencari service RustDesk..."

systemctl daemon-reload

SERVICE=""

for candidate in rustdesk.service rustdesk; do
    if systemctl list-unit-files "$candidate" --no-legend 2>/dev/null | grep -q "$candidate"; then
        SERVICE="$candidate"
        break
    fi
done

if [[ -n "$SERVICE" ]]; then
    systemctl enable --now "$SERVICE"
    info "Service aktif: $SERVICE"
else
    warn "Service systemd tidak ditemukan."
    warn "Silakan jalankan aplikasi RustDesk dari desktop."
fi

echo
echo "======================================"
echo "       INSTALLATION FINISHED"
echo "======================================"

if command -v rustdesk >/dev/null 2>&1; then
    echo
    info "RustDesk ID:"
    rustdesk --get-id || true
else
    warn "Command rustdesk tidak ditemukan."
fi

echo
echo "======================================"
echo " KONFIGURASI LANJUTAN"
echo "======================================"

echo "1. Buka RustDesk di desktop Raspberry Pi."
echo "2. Masuk ke Settings > Security."
echo "3. Atur permanent password yang kuat."
echo "4. Pastikan service RustDesk berjalan."
echo "5. Catat RustDesk ID untuk koneksi dari laptop."

echo
info "Cek status service:"
if [[ -n "$SERVICE" ]]; then
    systemctl status "$SERVICE" --no-pager || true
fi

echo
info "Installer selesai."


