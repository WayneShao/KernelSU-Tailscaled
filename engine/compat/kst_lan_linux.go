// SPDX-License-Identifier: BSD-3-Clause

package ipnlocal

import (
	"context"
	"net"
	"net/netip"
	"os"
	"slices"
	"strconv"
	"strings"
	"time"

	"github.com/tailscale/netlink"
	"go4.org/netipx"
	"golang.org/x/sys/unix"
	"tailscale.com/ipn"
	"tailscale.com/net/netmon"
	"tailscale.com/net/tsaddr"
	"tailscale.com/tailcfg"
	"tailscale.com/types/key"
	"tailscale.com/wgengine/magicsock"
)

// Only affect OS subnet routes. Leave WireGuard peer selection, ACLs, exit
// defaults, service addresses and the host's policy rules under their owners.
func kstLANEnabled(p ipn.PrefsView) bool {
	mode := os.Getenv("KST_LAN_MODE")
	return (mode == "local" || mode == "auto") && os.Getenv("KST_LOCAL_LAN_TUN") != "" && p.Valid() && p.RouteAll() &&
		(p.ExitNodeID() == "" && !p.ExitNodeIP().IsValid() && !p.AutoExitNode().IsSet() || p.ExitNodeAllowLANAccess())
}

func kstLANInterface(name string) bool {
	for _, prefix := range []string{"wlan", "eth", "swlan"} {
		if suffix, ok := strings.CutPrefix(name, prefix); ok {
			_, err := strconv.ParseUint(suffix, 10, 16)
			return err == nil
		}
	}
	return false
}

type kstLink struct {
	name  string
	index int
	addr  netip.Prefix
	gw    netip.Addr
}

func kstLinks(state *netmon.State, table []netlink.Route, tun string) []kstLink {
	// Match both a live address and its kernel-generated, directly connected
	// route. A VPN /1 or a route with a gateway is never evidence of a LAN.
	var links []kstLink
	for name, ips := range state.InterfaceIPs {
		dev := state.Interface[name]
		if name == tun || !kstLANInterface(name) || !dev.IsUp() || dev.Flags&net.FlagRunning == 0 ||
			dev.Flags&(net.FlagLoopback|net.FlagPointToPoint) != 0 {
			continue
		}
		for _, ip := range ips {
			p := ip.Masked()
			// Bound untrusted DHCP masks and exclude public space, CGNAT, fake
			// IP pools in 198.18/15, link-local addresses and Tailscale ULA.
			if !ip.Addr().IsPrivate() || p.IsSingleIP() || p.Overlaps(tsaddr.TailscaleULARange()) ||
				(ip.Addr().Is4() && p.Bits() < 16) || (ip.Addr().Is6() && p.Bits() < 64) {
				continue
			}
			connected := false
			var gateway netip.Addr
			for _, rt := range table {
				// A tethering/downstream interface has no default gateway on
				// this link. Android stores uplink defaults in per-network tables.
				if rt.LinkIndex == dev.Index && rt.Table != 52 && rt.Type == unix.RTN_UNICAST && len(rt.MultiPath) == 0 && rt.Gw != nil {
					if ones, _ := kstMask(rt.Dst); ones == 0 {
						gw, _ := netip.AddrFromSlice(rt.Gw)
						gw = gw.Unmap()
						if gw != ip.Addr() && (p.Contains(gw) || (ip.Addr().Is6() && gw.Is6() && gw.IsLinkLocalUnicast())) {
							gateway = gw
						}
					}
				}
				if rt.Table != unix.RT_TABLE_MAIN || rt.Dst == nil {
					continue
				}
				dst, ok := netipx.FromStdIPNet(rt.Dst)
				if !ok || dst.Bits() < p.Bits() || !p.Overlaps(dst) {
					continue
				}
				// Ambiguous or more specific competing main routes fail closed.
				if dst != p || rt.LinkIndex != dev.Index || rt.Protocol != unix.RTPROT_KERNEL ||
					rt.Type != unix.RTN_UNICAST || rt.Gw != nil || len(rt.MultiPath) != 0 ||
					(rt.Scope != unix.RT_SCOPE_LINK && !(ip.Addr().Is6() && rt.Scope == unix.RT_SCOPE_UNIVERSE)) {
					connected = false
					break
				}
				connected = true
			}
			if connected && gateway.IsValid() {
				links = append(links, kstLink{name, dev.Index, ip, gateway})
			}
		}
	}
	return links
}

func kstMask(dst *net.IPNet) (int, int) {
	if dst == nil {
		return 0, 0
	}
	return dst.Mask.Size()
}

// A proof is valid only for a specific peer, link and exact advertised subnet.
// No addresses are guessed. In particular the advertiser need not be a gateway.
type kstCandidate struct {
	link     kstLink
	stable   tailcfg.StableNodeID
	node     key.NodePublic
	disco    key.DiscoPublic
	endpoint netip.AddrPort
}

func kstCandidateFor(link kstLink, state *netmon.State, peers []tailcfg.NodeView) (kstCandidate, bool) {
	var owner tailcfg.NodeView
	lan := link.addr.Masked()
	for _, peer := range peers {
		for _, p := range peer.PrimaryRoutes().All() {
			if p.Bits() < lan.Bits() || !p.Overlaps(lan) {
				continue
			}
			if p != lan || owner.Valid() {
				return kstCandidate{}, false
			}
			owner = peer
		}
	}
	if !owner.Valid() || owner.Expired() || owner.UnsignedPeerAPIOnly() || owner.IsWireGuardOnly() || owner.IsJailed() ||
		owner.Key().IsZero() || owner.DiscoKey().IsZero() || owner.StableID() == "" || !slices.Contains(owner.AllowedIPs().AsSlice(), lan) {
		return kstCandidate{}, false
	}
	for _, peer := range peers {
		if peer.ID() != owner.ID() && (peer.DiscoKey() == owner.DiscoKey() || peer.Key() == owner.Key()) {
			return kstCandidate{}, false
		}
	}
	for _, ep := range owner.Endpoints().All() {
		if ep.Port() != 0 && lan.Contains(ep.Addr()) && !state.HasIP(ep.Addr()) && ep.Addr() != lan.Addr() && ep.Addr() != netipx.PrefixLastIP(lan) {
			return kstCandidate{link, owner.StableID(), owner.Key(), owner.DiscoKey(), ep}, true
		}
	}
	return kstCandidate{}, false
}

type kstLANState map[kstCandidate]*kstProof

type kstProof struct {
	cancel   context.CancelFunc
	verified bool
}

func (s *kstLANState) reset() {
	for _, p := range *s {
		p.cancel()
	}
	*s = nil
}

// Start no timers unless an actual overlap has a unique candidate. All I/O
// runs outside b.mu. Discard completions from earlier links or profiles.
func (b *LocalBackend) kstRunProbe(ctx context.Context, c kstCandidate, proof *kstProof) {
	probe := magicsock.NewKSTLANProbe(c.link.name, c.link.addr.Addr(), c.endpoint)
	defer probe.Close()
	for attempt := 0; ctx.Err() == nil; attempt++ {
		ok := probe.Check(ctx, b.MagicConn(), c.node, c.disco)
		b.mu.Lock()
		if ctx.Err() != nil || b.shutdownCalled || b.kstLAN[c] != proof {
			b.mu.Unlock()
			return
		}
		if ok != proof.verified {
			proof.verified = ok
			b.logf("kst: authenticated local subnet match=%t on %s", ok, c.link.name)
			b.authReconfigLocked()
		}
		b.mu.Unlock()
		delay := 30 * time.Second
		if !ok && attempt < 2 {
			delay = 3 * time.Second
		}
		select {
		case <-ctx.Done():
			return
		case <-time.After(delay):
		}
	}
}

func (b *LocalBackend) kstSubnetRoutesLocked(routes []netip.Prefix, prefs ipn.PrefsView) []netip.Prefix {
	state := b.interfaceState
	if !kstLANEnabled(prefs) || state == nil || !slices.ContainsFunc(routes, func(p netip.Prefix) bool {
		return p.Bits() > 0 && !p.IsSingleIP() && p.Addr().IsPrivate() && !p.Overlaps(tsaddr.TailscaleULARange())
	}) {
		b.kstLAN.reset()
		return routes
	}
	table, err := netlink.RouteListFiltered(netlink.FAMILY_ALL, &netlink.Route{Table: unix.RT_TABLE_UNSPEC}, netlink.RT_FILTER_TABLE)
	if err != nil {
		b.kstLAN.reset()
		return routes
	}
	links := kstLinks(state, table, os.Getenv("KST_LOCAL_LAN_TUN"))
	var lans []netip.Prefix
	var peers []tailcfg.NodeView
	next := make(kstLANState)
	for _, link := range links {
		p := link.addr.Masked()
		if os.Getenv("KST_LAN_MODE") == "local" {
			lans = append(lans, p)
			continue
		}
		if !slices.Contains(routes, p) || len(next) >= 4 || b.keyExpired {
			continue
		}
		if peers == nil {
			peers = b.currentNode().Peers()
		}
		c, ok := kstCandidateFor(link, state, peers)
		if !ok || next[c] != nil {
			continue
		}
		proof := b.kstLAN[c]
		if proof == nil {
			ctx, cancel := context.WithCancel(b.ctx)
			proof = &kstProof{cancel: cancel}
			b.goTracker.Go(func() { b.kstRunProbe(ctx, c, proof) })
		}
		delete(b.kstLAN, c)
		next[c] = proof
		if proof.verified {
			lans = append(lans, p)
		}
	}
	b.kstLAN.reset()
	b.kstLAN = next
	return kstExcludeLAN(routes, lans)
}

func kstExcludeLAN(routes, lans []netip.Prefix) []netip.Prefix {
	if len(lans) == 0 {
		return routes
	}
	var out []netip.Prefix
	for _, dst := range routes {
		var split *netipx.IPSetBuilder
		if dst.Bits() > 0 && !dst.IsSingleIP() {
			for _, lan := range lans {
				if dst.Overlaps(lan) {
					if split == nil {
						split = new(netipx.IPSetBuilder)
						split.AddPrefix(dst)
					}
					split.RemovePrefix(lan)
				}
			}
		}
		if split == nil {
			out = append(out, dst)
			continue
		}
		remaining, err := split.IPSet()
		if err != nil {
			return routes
		}
		out = append(out, remaining.Prefixes()...)
	}
	tsaddr.SortPrefixes(out)
	return out
}
