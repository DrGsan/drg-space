# Federation

Federation connects independently operated workspaces after explicit trust setup. Ordinary login, notes, files and local collaboration do not require federation.

The application has separate site-level roles and shared-space permissions. Local authorization continues to apply to shared content; knowledge of a remote page or attachment identifier is not permission to read it. Revoked users lose new access. Restoration and account deletion also invalidate the relevant federation state.

Federation uses its own authenticated TLS endpoint, normally port 8444. Set FEDERATION_PUBLIC_URL only when enabling it; preserve the existing bind/address settings. The optional compose.federation.yaml exposes that endpoint, bound to localhost unless FEDERATION_BIND_ADDRESS is explicitly changed. Ordinary website HTTPS and federation TLS may use different endpoints.

Do not expose an unconfigured endpoint or trust arbitrary certificate headers. Verify the advertised hostname, routing, mutual authentication and access revocation between two disposable test instances before enabling federation on a working installation.

The [Share menu](sharing.md) lists accepted external friends alongside local friends. The owner's server checks access on each operation. Open a friend's entry under Shared to request their catalog. Shared notes use the regular block editor and permissions. File transfers and invitations are bounded and authenticated. Federated personal calls use the private WebRTC/TURN transport; group invitation rooms use LiveKit. See voice-calls.md for transport requirements.

## Private chat attachments

A message can carry up to ten files of 50 MiB each and an optional caption. The browser uploads one file at a time. The message becomes available only after all files have arrived. An interrupted batch can be retried, and unfinished uploads expire. Single files retain their original message format. Both servers must support attachments. The sender's server stores the encrypted object and charges the sender's normal quota. The recipient's server keeps the message and file metadata. It streams the bytes through the authenticated federation connection when the recipient downloads the file. The recipient's storage quota is unaffected by a download.

Each server checks current friendship, chat access, the exact message and the history retention period. The source also checks that the file is attached to the sender's copy of that message. File requests return downloadable bytes and filenames. Revoking friendship or clearing the relevant history cuts off subsequent downloads. Loss of connectivity leaves the message available for retry or a later download.

## Proposed Drive sharing contract

The owner selects one regular Drive file and one mutually accepted federated contact. The source creates a read-only grant tied to that file, recipient, server and grant revision. The recipient sees the file's name, size and sender in a shared-files list. The file stays in the source server's existing storage under the owner's quota. A personal copy, if offered later, is an explicit action that uses the recipient's quota.

The download request is made through the recipient's authenticated server. The source verifies the signed request, active friendship, exact grant, current owner and live file on each download. The grant exposes only the selected object. Each new grant requires an explicit owner action, and a replacement file needs its own grant.

Revocation immediately invalidates the grant revision on the source. Subsequent requests and the next part of an in-progress transfer fail. Trashing the file, removing its owner or losing access to its source workspace also invalidates the grant. Copies already downloaded remain with the recipient. The interface should distinguish an unavailable source from a revoked share.

Acceptance requires two independent installations, both directions, a non-recipient on a trusted peer, direct-link tests, quota checks, interruption and recovery, and revocation during and after a download. Drive sharing under this contract is a future implementation step.

Keep federation identities, private keys and working data with the existing volume. Do not copy another installation's identity into a new independent server. Backups are governed by the same schema/key compatibility requirements as the rest of the application.

## Reminder lists

Use the list's existing participant form to invite a local friend or an external friend. The recipient accepts the invitation before reading the contents. The list and reminders are stored on the owner’s server, and accepted participants can add, edit, complete, reorder and delete reminders in the list. The owner manages the list and can revoke access. Each request checks current friendship, the exact list and the invitation used to join it.

Invitations appear in the web notification inbox, with the sender’s server shown for an external friend. Accept or decline there. If the other server is temporarily unavailable, Space retries delivery until the invitation expires. The owner’s server applies a withdrawal immediately and removes the inbox action on the other server when delivery resumes.
