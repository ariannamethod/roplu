#!/bin/sh
# Invoked by the disposable VM's init after mounting private state and payload.
set -eu
cd /payload
sha256sum -c SHA256SUMS
mode=
set -f
read -r options < /proc/cmdline
for option in $options; do
    case "$option" in roplu.mode=*) mode=${option#roplu.mode=} ;; esac
done
set +f
root=/state/controller
state=/state/history
previous=0.1.0
candidate=0.2.0
if [ ! -f "roplu-$previous-py3-none-any.whl" ]; then previous=$candidate; fi
ctrl() { "$root/current/bin/roplu" --home "$state" --json "$@"; }
admin() { "$root/current/bin/roplu-admin" --home "$state" "$@"; }
verify() { "$root/current/bin/python" -I /payload/verify.py "$1"; }
install_version() {
    wheel="roplu-$1-py3-none-any.whl"
    sh install.sh "$wheel" "$(sha256sum "$wheel" | cut -d' ' -f1)" "$root/versions/$1"
}

modprobe overlay
dockerd --bridge=none --iptables=false --ip6tables=false --ip-forward=false \
    --ip-masq=false --storage-driver=overlay2 --data-root=/state/engine \
    --exec-opt native.cgroupdriver=cgroupfs > /run/dockerd.log 2>&1 &
pid=$!
trap 'if [ "$?" != 0 ]; then tail -25 /run/dockerd.log; fi' EXIT
for _ in $(seq 1 90); do
    grep -q 'API listen on' /run/dockerd.log && break
    kill -0 "$pid"
    sleep 1
done
docker info --format '{{.ServerVersion}} {{.Architecture}} {{.ID}}'
docker info --format '{{.ID}}' > /run/engine-id
image=sha256:7dfa97071740a6730106eca79b14d317ab14856f0f1e0ada9e911f50f1ddfaa9
if [ "$mode" = setup ]; then
    test ! -e "$state" && test ! -e "$root" || exit 1
    docker load -q -i /payload/node.tar
fi
test "$(docker image inspect --format '{{.Os}}/{{.Architecture}} {{.Id}}' "$image")" = "linux/amd64 $image"
if [ "$mode" = console ]; then
    export PATH="$root/current/bin:$PATH"
    cd /state
    echo 'Private guest console. Use roplu --home /state/history status. Type exit to power off.'
    exec /bin/sh -i
fi
test -z "$(docker ps -aq)"
case "$mode" in
    setup)
        mkdir -p "$root/versions"
        install_version "$previous"
        ln -s "versions/$previous" "$root/current"
        ctrl status
        admin drain
        admin backup /state/previous.bak
        if [ "$previous" != "$candidate" ]; then
            install_version "$candidate"
            admin activate "$root" "$candidate"
        fi
        admin resume
        ctrl doctor
        printf '[roplu]\ntimeout_s = 120\nheartbeat_ttl_s = 1800\n' > /run/config.toml
        ctrl --config /run/config.toml demo > /state/result.json || { ctrl pending; exit 1; }
        cat /state/result.json
        test -z "$(docker ps -aq)"
        admin drain
        admin backup /state/candidate.bak
        verify "$candidate"
        ;;
    rollback)
        verify "$candidate"
        mkdir "$root/versions/0.0.0"
        mkdir "$root/versions/0.0.0/bin"
        printf '#!/bin/sh\nexit 1\n' > "$root/versions/0.0.0/bin/roplu"
        chmod 700 "$root/versions/0.0.0/bin/roplu"
        if admin activate "$root" 0.0.0; then exit 1; fi
        test "$(readlink "$root/current")" = "versions/$candidate"
        echo "Rejected failed status probe and restored previous link"
        if [ "$previous" != "$candidate" ]; then admin activate "$root" "$previous"; fi
        verify "$previous"
        ;;
    recover)
        verify "$previous"
        if [ "$previous" != "$candidate" ]; then admin activate "$root" "$candidate"; fi
        verify "$candidate"
        ctrl doctor
        ;;
    check)
        verify "$candidate"
        ctrl doctor
        ;;
    *) exit 2 ;;
esac
