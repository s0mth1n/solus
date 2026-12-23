#!/bin/sh
# One-time Termux setup for solus on the A34.
# After this, put keys in ~/.stick.env and start with scripts/run.sh.
set -e
pkg install -y python python-pip git
pip install -r requirements.txt
# boot autostart
mkdir -p ~/.termux/boot
cat > ~/.termux/boot/solus.sh <<'EOF'
#!/bin/sh
cd "$HOME/solus" && nohup sh scripts/run.sh >> "$HOME/solus.log" 2>&1 &
EOF
chmod +x ~/.termux/boot/solus.sh
echo "done. Next: write ~/.stick.env (chmod 600), copy config.example.yaml to config.yaml, fill telegram + providers."
echo "Phone-side (one time, on the phone itself):"
echo "  - Developer Options: disable child process restrictions (phantom process killer)"
echo "  - Android settings: Termux battery = Unrestricted"
echo "  - install and open Termux:Boot once"
