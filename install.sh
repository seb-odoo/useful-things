#!/bin/bash

# into ~/.bashrc: source ~/repo/useful-things/.bashrc
sudo add-apt-repository ppa:git-core/ppa
sudo apt-get update
sudo apt-get install -y git vim terminator tmux htop meld gimp \
    postgresql postgresql-server-dev-all \
    build-essential python3-dev python3-pip python3-venv python3-setuptools python3-wheel \
    libxml2-dev libxslt1-dev libpq-dev libldap2-dev libsasl2-dev libssl-dev \
    zlib1g-dev libxml2-utils inotify-tools fonts-noto

# sandboxing for ai
sudo apt-get install -y bubblewrap apparmor-profiles
sudo ln -sfn /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser /etc/apparmor.d/bwrap-userns-restrict

# No superuser: a dev container shares this role, see devcontainer/README.md.
sudo -u postgres createuser --createdb "$USER"

DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"

if [ -z "$1" ]; then
    REPO="${DIR}/.."
else
    REPO="$1"
fi

ln -sfn "${DIR}/.odoorc-dev" ~/.odoorc
ln -sfn "${DIR}/.gitconfig" ~/.gitconfig
# Your [user] (and commit signing, if any) go in ~/.gitconfig.local, which .gitconfig includes.
touch ~/.gitconfig.local
ln -sfn "${DIR}/.odoorc-dev" "${REPO}/.odoorc"
mkdir -p ~/.config/terminator
ln -sfn "${DIR}/terminator-config" ~/.config/terminator/config

# Bind-mount source for the dev container's shared test-warden Chrome cache (must pre-exist).
# TestWarden itself is cloned+built separately (git@github.com:tsm-odoo/TestWarden.git).
mkdir -p ~/.cache/warden

OC_REPO="${REPO}/odoo"
git clone git@github.com:odoo/odoo.git -v -o odoo "${OC_REPO}"
(cd "${OC_REPO}" && git remote add odoo-dev git@github.com:odoo-dev/odoo.git)

OE_REPO="${REPO}/enterprise"
git clone git@github.com:odoo/enterprise.git -v -o odoo "${OE_REPO}"
(cd "${OE_REPO}" && git remote add odoo-dev git@github.com:odoo-dev/enterprise.git)

OT="${REPO}/design-themes"
git clone git@github.com:odoo/design-themes.git -v -o odoo "${OT}"
(cd "${OT}" && git remote add odoo-dev git@github.com:odoo-dev/design-themes.git)

# in repo, with venv on:
(
    cd "${OC_REPO}" && \
    pip install --upgrade pip && \
    pip install setuptools wheel setuptools_rust && \
    pip install -r requirements.txt && \
    pip install psycopg2-binary pudb websocket-client phonenumbers pre-commit markdown geoip2 pdfminer.six && \
    pip install -U pyopenssl cryptography && \
    pip install fire rich  # for pfb and bundle scripts
)
