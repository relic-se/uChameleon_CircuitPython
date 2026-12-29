#!/bin/sh

# SPDX-FileCopyrightText: Copyright 2026 Cooper Dalrymple (@relic-se)
#
# SPDX-License-Identifier: MIT

# Allow board id to be passed as positional argument
if [[ -z $1 ]];
then 
    BOARD_ID="raspberry_pi_pico2"
else
    BOARD_ID="$1"
fi

# build.py names the bundle, and the folder inside it, after the repository on GitHub. That is not
# always the name of this folder: a git worktree or a clone into another folder has its own name.
BUNDLE_COUNT="$(ls ../dist/*.zip 2>/dev/null | wc -l)"
if [ "${BUNDLE_COUNT}" -eq 0 ]; then
    echo "Could not find a program bundle in ../dist, run build.py first."
    exit 1
fi
if [ "${BUNDLE_COUNT}" -gt 1 ]; then
    echo "Found more than one program bundle in ../dist, run build.py again."
    exit 1
fi
NAME="$(basename "$(ls ../dist/*.zip)" .zip)"

echo "Installing requirements..."
circup install -r ../requirements.txt
echo ""

echo "Unpacking program..."
rm -rf "./${NAME}" || true
unzip "../dist/${NAME}.zip"
rm -rf "./${NAME}/lib" || true
echo ""

echo "Locating device path..."
DEVICE_PATH="$(circup list | perl -n -e "/Found device ${BOARD_ID} at (.*),/ && print \$1")"
echo "Found device at ${DEVICE_PATH}\n"

echo "Installing program..."
for dir in $(find ./${NAME} -mindepth 1 -type d)
do
    echo "Making directory ${DEVICE_PATH}${dir##./${NAME}}"
    mkdir "${DEVICE_PATH}${dir##./${NAME}}"
done
for file in $(find ./${NAME} -type f)
do
    echo "Copying ${file##./${NAME}/} to ${DEVICE_PATH}${file##./${NAME}}"
    cp "${file}" "${DEVICE_PATH}${file##./${NAME}}"
done
rm -rf "./${NAME}" || true
echo ""

echo "Copy complete!"
