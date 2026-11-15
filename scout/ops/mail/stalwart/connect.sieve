# System Sieve script "scout-connect" (work package M1, subsystem-mail.md sections 5.3 and 8).
# The connect stage of the SMTP delivery listener runs this script.
# It accepts only the fixed worker address. It closes each other connection.
# apply-config.sh writes the worker address on the network mail-ingest into the test below.
require ["variables", "reject"];

if not string :is "${env.remote_ip}" "@@WORKER_IP@@" {
    reject "554 5.7.1 This listener accepts only the Scout worker.";
}
