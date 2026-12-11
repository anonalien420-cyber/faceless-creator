#!/bin/sh
# Rebuild assets/music/deep-scan-bed.ogg.
# The file in git is the output of this command. It is original audio
# (two low sines plus filtered brown noise), not a downloaded track,
# and it is dedicated to the public domain in assets/music/LICENSE.
set -eu
cd "$(dirname "$0")"
ffmpeg -y \
  -f lavfi -i "sine=frequency=98:duration=24" \
  -f lavfi -i "sine=frequency=147:duration=24" \
  -f lavfi -i "anoisesrc=color=brown:duration=24:amplitude=0.15" \
  -filter_complex "[0:a]volume=0.08[a];[1:a]volume=0.05[b];[2:a]lowpass=f=280,volume=0.25[c];[a][b][c]amix=inputs=3:normalize=0,afade=t=in:st=0:d=1,afade=t=out:st=22:d=2" \
  -c:a libvorbis -q:a 2 deep-scan-bed.ogg
echo "Wrote $(pwd)/deep-scan-bed.ogg"
