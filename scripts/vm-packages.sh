#!/bin/bash
# Changed from noca-ui by jpliem (https://github.com/jpliem/noca-ui, Apache-2.0). See NOTICE.
# Run inside the Ubuntu VM. Optional. xdotool brings the browser to the front; the rest is for making and previewing documents.
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive
sudo -E apt-get update -qq
sudo -E apt-get install -y -qq --no-install-recommends xdotool libx11-6 \
  libreoffice-calc libreoffice-writer libreoffice-impress python3-openpyxl python3-docx python3-pip \
  poppler-utils fonts-liberation fonts-dejavu
# One exact version, so that a later release cannot change what runs in the VM.
sudo pip3 install --break-system-packages -q python-pptx==1.0.2
