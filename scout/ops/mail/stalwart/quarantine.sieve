# User Sieve script "scout-quarantine" of the account alerts@ (work package M1, subsystem-mail.md section 5.4).
# The ingest job writes "alert=quarantine" in X-Scout-Edge for each alerts@ message that is not
# from an allowed portal sender with DMARC pass. This script files that message into "Quarantine".
# The ingest job removes each X-Scout-Edge header of the sender before it adds its own header.
# Other messages continue to the normal spam decision (Inbox or Junk).
require ["fileinto", "mailbox"];

if header :contains "X-Scout-Edge" "alert=quarantine" {
    fileinto :create "Quarantine";
    stop;
}
