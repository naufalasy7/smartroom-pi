import serial
import serial.tools.list_ports
import time
import os

BAUDRATE = 115200

def scan_ports():
    return list(serial.tools.list_ports.comports())

def main():
    print("=" * 55)
    print("       ESP32 USB-TTY CONNECTION MONITOR")
    print("=" * 55)
    print("Monitoring port USB Serial...")
    print("Tekan CTRL+C untuk keluar.\n")

    previous_ports = set()

    while True:
        ports = scan_ports()
        current_ports = {p.device for p in ports}

        if current_ports != previous_ports:
            os.system("clear")
            print("=" * 55)
            print("       ESP32 USB-TTY CONNECTION MONITOR")
            print("=" * 55)

            if not ports:
                print("\n[OFFLINE] Tidak ada perangkat USB Serial.")
            else:
                for port in ports:
                    print("\n[DETECTED] Perangkat ditemukan!")
                    print(f"Port       : {port.device}")
                    print(f"Nama       : {port.description}")
                    print(f"Hardware ID: {port.hwid}")

                    if any(x in (port.description or "").lower()
                           for x in ["cp210", "ch340", "ftdi", "usb serial"]):
                        print("Status     : Kemungkinan ESP32 USB Serial")
                    else:
                        print("Status     : Perangkat Serial USB terdeteksi")

                    try:
                        ser = serial.Serial(
                            port.device,
                            BAUDRATE,
                            timeout=1
                        )
                        print(f"USB-TTY    : BERHASIL DIBUKA")
                        print(f"Baudrate   : {BAUDRATE}")
                        ser.close()
                    except Exception as e:
                        print(f"USB-TTY    : GAGAL DIBUKA ({e})")

            print("\nMonitoring perubahan koneksi...")
            previous_ports = current_ports

        time.sleep(1)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nMonitoring dihentikan.")
