// SPDX-License-Identifier: BSD-3-Clause

package magicsock

import (
	"bytes"
	"context"
	"crypto/rand"
	"net"
	"net/netip"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
	"tailscale.com/disco"
	"tailscale.com/tsconst"
	"tailscale.com/types/key"
)

// KSTLANProbe belongs to one link/endpoint and one goroutine. Keep the UDP
// port stable: the upstream receiver remembers it as a candidate endpoint.
type KSTLANProbe struct {
	iface  string
	local  netip.Addr
	dst    netip.AddrPort
	socket net.Conn
}

func NewKSTLANProbe(iface string, local netip.Addr, dst netip.AddrPort) *KSTLANProbe {
	return &KSTLANProbe{iface: iface, local: local, dst: dst}
}

func (p *KSTLANProbe) Close() {
	if p.socket != nil {
		p.socket.Close()
		p.socket = nil
	}
}

// Check sends one ordinary disco Ping, not a general magicsock ping:
// only the specified interface, local address and remote endpoint may be
// used. Never follow the tunnel, DERP, a relay, or a previously trusted path.
func (p *KSTLANProbe) Check(ctx context.Context, c *Conn, node key.NodePublic, dk key.DiscoPublic) bool {
	if c.onlyTCP443.Load() || c.SilentDisco() || dk.IsZero() || node.IsZero() {
		return false
	}
	c.mu.Lock()
	if c.closed || c.privateKey.IsZero() {
		c.mu.Unlock()
		return false
	}
	self := c.privateKey.Public()
	priv := c.discoAtomic.Private()
	c.mu.Unlock()
	c.peerMap.nodesMu.RLock()
	owners := c.peerMap.nodesOfDisco[dk]
	unique := len(owners) == 1 && owners.Contains(node)
	c.peerMap.nodesMu.RUnlock()
	if !unique || priv.IsZero() {
		return false
	}
	ctx, cancel := context.WithTimeout(ctx, 1250*time.Millisecond)
	defer cancel()
	if p.socket == nil {
		p.socket = kstDial(ctx, p.iface, p.local, p.dst)
	}
	if p.socket == nil || ctx.Err() != nil {
		return false
	}
	return kstChallenge(ctx, p.socket, self, priv, dk)
}

func kstDial(ctx context.Context, iface string, local netip.Addr, dst netip.AddrPort) net.Conn {
	if iface == "" || !local.IsPrivate() || !dst.Addr().IsPrivate() || local == dst.Addr() || dst.Port() == 0 {
		return nil
	}
	family, level, hops := "udp4", unix.IPPROTO_IP, unix.IP_TTL
	if local.Is6() {
		family, level, hops = "udp6", unix.IPPROTO_IPV6, unix.IPV6_UNICAST_HOPS
	}
	d := net.Dialer{LocalAddr: net.UDPAddrFromAddrPort(netip.AddrPortFrom(local, 0)), Control: func(_, _ string, raw syscall.RawConn) error {
		var err error
		if e := raw.Control(func(fd uintptr) {
			err = unix.SetsockoptString(int(fd), unix.SOL_SOCKET, unix.SO_BINDTODEVICE, iface)
			if err == nil {
				err = unix.SetsockoptInt(int(fd), unix.SOL_SOCKET, unix.SO_MARK, tsconst.LinuxBypassMarkNum)
			}
			if err == nil {
				err = unix.SetsockoptInt(int(fd), level, hops, 1)
			}
		}); e != nil {
			return e
		}
		return err
	}}
	conn, err := d.DialContext(ctx, family, dst.String())
	if err != nil {
		return nil
	}
	return conn
}

func kstChallenge(ctx context.Context, conn net.Conn, self key.NodePublic, priv key.DiscoPrivate, dk key.DiscoPublic) bool {
	deadline, _ := ctx.Deadline()
	if conn.SetDeadline(deadline) != nil {
		return false
	}
	from := conn.LocalAddr().(*net.UDPAddr).AddrPort()
	ping := disco.Ping{NodeKey: self}
	rand.Read(ping.TxID[:])
	shared := priv.Shared(dk)
	buf := priv.Public().AppendTo([]byte(disco.Magic))
	buf = append(buf, shared.Seal(ping.AppendMarshal(nil))...)
	if _, err := conn.Write(buf); err != nil {
		return false
	}
	var reply [512]byte
	// This socket can also receive the peer's discovery pings. Ignore those
	// and stale replies, subject to both a time and a packet budget.
	for range 16 {
		n, err := conn.Read(reply[:]) // connected UDP filters by source IP and port
		if err != nil || ctx.Err() != nil {
			return false
		}
		if kstValidPong(reply[:n], dk, shared, ping.TxID, from) {
			return true
		}
	}
	return false
}

func kstValidPong(pkt []byte, dk key.DiscoPublic, shared key.DiscoShared, tx [12]byte, from netip.AddrPort) bool {
	src, ok := disco.Source(pkt)
	if !ok || !bytes.Equal(src, dk.AppendTo(nil)) {
		return false
	}
	plain, ok := shared.Open(pkt[discoHeaderLen:])
	if !ok {
		return false
	}
	m, err := disco.Parse(plain)
	pong, ok := m.(*disco.Pong)
	return err == nil && ok && pong.TxID == tx && pong.Src == from
}
