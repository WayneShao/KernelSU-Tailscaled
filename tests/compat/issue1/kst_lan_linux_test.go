// SPDX-License-Identifier: BSD-3-Clause

package ipnlocal

import (
	"encoding/json"
	"net"
	"net/netip"
	"os"
	"slices"
	"testing"

	"github.com/tailscale/netlink"
	"golang.org/x/sys/unix"
	"tailscale.com/ipn"
	"tailscale.com/net/netmon"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/util/eventbus"
)

func TestKSTUplink(t *testing.T) {
	local := netip.MustParsePrefix("10.23.40.110/24")
	dev := &net.Interface{Name: "wlan0", Index: 23, Flags: net.FlagUp | net.FlagRunning}
	state := &netmon.State{InterfaceIPs: map[string][]netip.Prefix{"wlan0": {local}}, Interface: map[string]netmon.Interface{"wlan0": {Interface: dev}}}
	_, network, _ := net.ParseCIDR("10.23.40.0/24")
	connected := netlink.Route{LinkIndex: 23, Dst: network, Table: unix.RT_TABLE_MAIN, Type: unix.RTN_UNICAST, Scope: unix.RT_SCOPE_LINK, Protocol: unix.RTPROT_KERNEL}
	gateway := netlink.Route{LinkIndex: 23, Table: 1023, Type: unix.RTN_UNICAST, Gw: net.ParseIP("10.23.40.1")}
	links := kstLinks(state, []netlink.Route{connected, gateway}, "tailscale0")
	if len(links) != 1 {
		t.Fatal("Android per-network default missing")
	}
	other := connected
	other.LinkIndex = 26
	_, other.Dst, _ = net.ParseCIDR("10.23.40.0/25")
	for name, table := range map[string][]netlink.Route{
		"no-kernel-route": {gateway}, "hotspot": {connected}, "competing-route": {connected, gateway, other},
	} {
		t.Run(name, func(t *testing.T) {
			if len(kstLinks(state, table, "tailscale0")) != 0 {
				t.Fatal("ambiguous or downstream link accepted")
			}
		})
	}
	for _, bad := range []string{"tun0", "tailscale0", "ztwlan0", "rmnet_data0", "wlan0extra"} {
		if kstLANInterface(bad) {
			t.Errorf("accepted interface %s", bad)
		}
	}
	owner := tailcfg.Node{ID: 1, StableID: "advertiser", Key: key.NewNode().Public(), DiscoKey: key.NewDisco().Public(), PrimaryRoutes: []netip.Prefix{local.Masked()}, AllowedIPs: []netip.Prefix{local.Masked()}, Endpoints: []netip.AddrPort{netip.MustParseAddrPort("10.23.40.21:41641")}}
	if c, ok := kstCandidateFor(links[0], state, []tailcfg.NodeView{owner.View()}); !ok || c.endpoint != owner.Endpoints[0] {
		t.Fatal("non-gateway advertiser missing")
	}
	for name, edit := range map[string]func(*tailcfg.Node){
		"no-approval": func(n *tailcfg.Node) { n.AllowedIPs = nil }, "not-primary": func(n *tailcfg.Node) { n.PrimaryRoutes = nil },
		"expired": func(n *tailcfg.Node) { n.Expired = true }, "no-endpoint": func(n *tailcfg.Node) { n.Endpoints = nil },
		"self": func(n *tailcfg.Node) { n.Endpoints = []netip.AddrPort{netip.AddrPortFrom(local.Addr(), 41641)} },
	} {
		t.Run(name, func(t *testing.T) {
			bad := owner
			edit(&bad)
			if _, ok := kstCandidateFor(links[0], state, []tailcfg.NodeView{bad.View()}); ok {
				t.Error("invalid peer accepted")
			}
		})
	}
	duplicate := owner
	duplicate.ID = 2
	duplicate.PrimaryRoutes = nil
	duplicate.Key = key.NewNode().Public()
	if _, ok := kstCandidateFor(links[0], state, []tailcfg.NodeView{owner.View(), duplicate.View()}); ok {
		t.Fatal("ambiguous key accepted")
	}
}

func TestKSTPolicy(t *testing.T) {
	lan := netip.MustParsePrefix("10.23.40.0/24")
	keep := []netip.Prefix{netip.MustParsePrefix("0.0.0.0/0"), netip.MustParsePrefix("100.64.0.0/10"), netip.MustParsePrefix("10.23.40.9/32"), netip.MustParsePrefix("fd7a:115c:a1e0::/48"), netip.MustParsePrefix("192.168.8.0/24")}
	for _, r := range keep {
		if !slices.Equal(kstExcludeLAN([]netip.Prefix{lan, r}, []netip.Prefix{lan}), []netip.Prefix{r}) {
			t.Errorf("lost protected route %v", r)
		}
	}
	remaining := kstExcludeLAN([]netip.Prefix{netip.MustParsePrefix("10.23.0.0/16")}, []netip.Prefix{lan})
	if len(remaining) != 8 || slices.ContainsFunc(remaining, func(p netip.Prefix) bool { return p.Overlaps(lan) }) {
		t.Fatal("incorrect split")
	}
	t.Setenv("KST_LOCAL_LAN_TUN", "tailscale0")
	for _, mode := range []string{"auto", "local", "tailscale", ""} {
		t.Setenv("KST_LAN_MODE", mode)
		p := ipn.Prefs{RouteAll: true}
		if kstLANEnabled(p.View()) != (mode == "auto" || mode == "local") {
			t.Errorf("incorrect mode %q", mode)
		}
		p.ExitNodeID = "exit"
		if kstLANEnabled(p.View()) {
			t.Fatal("strict exit by ID")
		}
		p.ExitNodeID = ""
		p.ExitNodeIP = netip.MustParseAddr("100.64.13.20")
		if kstLANEnabled(p.View()) {
			t.Fatal("strict exit by IP")
		}
		p = ipn.Prefs{}
		if kstLANEnabled(p.View()) {
			t.Fatal("subnet routes disabled")
		}
	}
}

// Optional read-only device preflight. Pipe `tailscale debug netmap` on the
// same device. Never print or save the map or send a probe from this test.
func TestKSTReadOnly(t *testing.T) {
	if os.Getenv("KST_READONLY") != "1" {
		t.Skip("requires local netmap on stdin")
	}
	var nm struct{ Peers []tailcfg.NodeView }
	if json.NewDecoder(os.Stdin).Decode(&nm) != nil || len(nm.Peers) == 0 {
		t.Fatal("netmap unavailable")
	}
	bus := eventbus.New()
	defer bus.Close()
	mon, err := netmon.New(bus, func(string, ...any) {})
	if err != nil {
		t.Fatal("netmon failed")
	}
	defer mon.Close()
	state := mon.InterfaceState()
	table, err := netlink.RouteListFiltered(netlink.FAMILY_ALL, &netlink.Route{Table: unix.RT_TABLE_UNSPEC}, netlink.RT_FILTER_TABLE)
	if err != nil {
		t.Fatal("route snapshot failed")
	}
	links := kstLinks(state, table, "tailscale0")
	for _, link := range links {
		if _, ok := kstCandidateFor(link, state, nm.Peers); ok {
			t.Logf("PASS %s has a unique local candidate for an approved primary route", link.name)
			return
		}
	}
	t.Fatalf("no unique candidate on %d eligible uplinks", len(links))
}
