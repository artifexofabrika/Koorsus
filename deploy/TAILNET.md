# TAILNET.md - reaching an appliance, and taking that away again

The support path is a Tailscale tailnet. Without it nobody can reach the unit and
no update can be delivered; with it, support is a private network between the
plant and us rather than a tunnel we open over the internet.

**The network belongs to the plant.** That is the whole point: it is revocable,
it is auditable by their IT department, and it does not depend on trusting us.
Two ways to get there, and the second is offered because most plants under $15M a
year do not have an IT department to do the first.

## Option A - the plant's IT department sets it up

They own the tailnet already, or they create one. They add the appliance as a
node. They do not give us an admin role.

1. On the appliance, as root: `tailscale up --authkey=<key they generate>`
2. Confirm the node appears in their admin console and is approved.
3. Record the machine name: `tailscale status --json | ... DNSName`.
4. They grant access to the ports in the ACL below. Nothing else.

## Option B - we set it up and hand it over

Only this way round: **the tailnet is created under the plant's identity, with a
plant administrator named on it, and we are invited as a node.** Creating it on
our account and giving the plant membership makes revocation a courtesy rather
than a right, and every sentence we publish about their control becomes false.

1. The plant nominates an administrator and gives us a temporary invite.
2. We install Tailscale on the appliance and join it to their tailnet.
3. We configure the ACL below.
4. Handover: the plant administrator confirms they can remove our node, and we
   remove any admin role we were given. Do not close the job until they have
   removed and re-added us once, so both sides have seen it work.

## The ACL

Only the application ports, only from the plant's own network and our support
node. The LLM on 8080 is loopback-only and must never be exposed.

    myarra     5002/tcp    the PWA the floor uses
    koorsus    5003/tcp    the document assistant
    koorsus    5000/tcp    legacy, if the site still runs it
    ssh         22/tcp     support only, and only if the plant wants it

## Offboarding, and what it must actually do

1. The plant removes our node from their tailnet. Nothing else is required, and
   that is the point: their action, their control, effective immediately.
2. If we held the admin role, it is removed and the plant administrator confirms.
3. `tailscale logout` on the appliance is optional. It drops the node from
   whatever tailnet it is on, and is the right thing when a unit is returned or
   resold.
4. The appliance keeps running. Losing the tailnet loses support, not production.

## Verifying it, on both sides

From the plant side: our node is absent from their machine list, and a connection
attempt to 5002 fails. From our side: `tailscale status` shows the node gone.
A revocation that does not drop an established session is worse than none,
because the plant believes they have removed us.

## After a restore onto bare hardware

The unit comes back without the tailnet, because Tailscale is installed by the OS
and joined per site - it is not in the backup and must not be. Re-join it before
declaring the restore finished, or the plant has an appliance nobody can support.
install.sh refuses to install without tailscaled for exactly this reason.

## Certificates

The unit currently serves a development certificate (mkcert), which is why a
tablet that has never seen it shows a warning before the PWA installs. The
tailnet can issue a real certificate for the machine name:

    sudo tailscale cert koorsus.tail42bd57.ts.net

Point `MYARRA_TLS_CERT` and `MYARRA_TLS_KEY` in /etc/myarra/appliance.env at the
issued files and restart. Tailnet certificates expire and must be renewed; there
is no automatic renewal in place yet, and until there is, note the expiry date in
the site record.
