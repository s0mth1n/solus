#!/bin/sh
# One-time Termux setup for stick on the A34.
# After this, put keys in ~/.stick.env and start with scripts/run.sh.
set -e
pkg install -y python python-pip git
pip install -r requirements.txt
# boot autostart
mkdir -p ~/.termux/boot
cat > ~/.termux/boot/stick.sh <<'EOF'
#!/bin/sh
cd "$HOME/stick" && nohup sh scripts/run.sh >> "$HOME/stick.log" 2>&1 &
EOF
chmod +x ~/.termux/boot/stick.sh
echo "done. Next: write ~/.stick.env (chmod 600), copy config.example.yaml to config.yaml, fill telegram + providers."
echo "Phone-side (one time, on the phone itself):"
echo "  - Developer Options: disable child process restrictions (phantom process killer)"
echo "  - Android settings: Termux battery = Unrestricted"
echo "  - install and open Termux:Boot once"
