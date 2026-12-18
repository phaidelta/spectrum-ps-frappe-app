# Spectrum PS Automations

This document describes the app's current automatic behavior: Frappe document
events registered in `spectrum_ps/hooks.py`, app install/migrate setup, and the
most important effects those handlers have on linked records and integrations.
When behavior changes, update this document alongside the implementation and
tests. The hook registry and handler code remain authoritative.

Wherever this document says an error is logged or written to the Error Log, the
app uses `spectrum_ps.logger.log_error`. It creates the Error Log (visible in the
desk and admin UI) and also writes the same title, reference, Error Log name and
traceback to `spectrum_ps.log` (bench `logs/` and the site's `logs/` folder). If
the Error Log can't be saved, the original error still goes to the file.

## User

Registered on `on_update` by
`spectrum_ps.spectrum_ps.doc_events.user.check_and_add_role`.

- If the user has the `Spectrum PS User` role but not the `Raven User` role,
  add `Raven User` and show an alert. The handler does not remove roles.
- If the user has `System Manager`, add any of `SYSTEM_MANAGER_COMPANION_ROLES`
  (`config/logic_config.py`: Sales Manager, Sales Master Manager, Item Manager,
  Accounts Manager, Stock Manager) they lack and that exist on the site, and
  show an alert. ERPNext gives System Manager no rights on business doctypes
  such as Item Price, Item or Sales Invoice cancel; only the first user made by
  the setup wizard gets every role. Removing System Manager does not remove
  these roles.
- If the user has the `Technician` role and no `Technician` DocType record is
  linked to that user, create one with `user` set to the User document and
  `technician_name` set to the user's full name (or the user ID if no full name
  is available). Other Technician fields keep their DocType defaults.
- Technician creation is checked by the linked `user`, so subsequent User
  updates do not create a duplicate Technician.
- Removing the `Technician` role does not delete the Technician record: it stays
  for the technician's details, but the user is no longer a technician (see
  "Who Is a Technician").

## Who Is a Technician

`spectrum_ps/technicians.py` (`technician_user_ids`, `is_technician`) is the
single rule: a user is a technician if and only if they have the `Technician`
role. A `Technician` record without the role does not count. Chat auto-add,
chat sender roles and technician removal from inactive ticket chats all use it.

- Every technician should have a Technician record. The User hook above creates
  it when the role is given, and inserting a Technician record gives the role
  (deleting the record removes it). A user with the role but no record is still
  treated as a technician, and a warning naming them is written to the
  `spectrum_ps` log; saving the User creates the record.

## Customer and Raven Bot

`Customer.after_insert` calls
`spectrum_ps.spectrum_ps.doc_events.customer.create_customer_bot`.

- Ensure a Raven Bot named `<Customer ID> (Customer)` exists and link it to the
  Customer's `custom_raven_bot` field. Existing matching bots are reused.
- The Customer and Raven Bot changes are performed as the configured system
  manager. Creating/relinking the bot also synchronizes its Raven User.
- If a Customer does not exist when its bot must be created, the handler raises
  a validation error.
- A new bot is inserted through `spectrum_ps.raven_bots.insert_party_bot`. If a
  Raven User with the bot's name is left over from a deleted bot, the new bot
  is linked to it (Raven then re-enables it) instead of Raven inserting a second
  Raven User with the same name, which failed with DuplicateEntryError. A Raven
  User of that name that is not a bot, or belongs to another bot, raises a
  validation error.

Why leftovers exist: Raven's own `RavenBot.on_trash` never deletes the bot's
Raven User (it clears `raven_user` before passing it to `delete_doc`), so every
bot deleted outside this app, or before this fix, leaves its Raven User behind.

`Raven Bot.on_update` calls
`spectrum_ps.spectrum_ps.doc_events.customer.sync_customer_raven_user` and
`spectrum_ps.spectrum_ps.doctype.realtor.realtor.sync_realtor_raven_user`.

- Find the Customer linked to that bot and update its Raven User's `full_name`
  and `first_name` to match the Customer. The Realtor handler does the same for
  a Realtor's bot, using `realtor_name` (first word as `first_name`).
- If there is no linked Customer (or Realtor), that handler skips. If the bot
  has no linked Raven User, the handler raises an error.
- After changing a name, the handler clears Raven's cached user list
  (`raven.api.raven_users.get_users`, which the chat apps read names from) and
  clears it again after the transaction commits
  (`spectrum_ps.raven_bots.clear_raven_user_list_cache`). Raven clears it only
  before commit, so a request in between could cache the bot's old name (its ID,
  such as `RLT-00005`) until the next Raven User save.
- The chat apps label a bot sender as `Name (Realtor)` or `Name (Customer)` by
  looking up the Realtor (`raven_bot`) or Customer (`custom_raven_bot`) that
  links the bot, so they never show the bot ID.

`Customer.on_trash` calls
`spectrum_ps.spectrum_ps.doc_events.customer.remove_customer_bot`.

- Clear the Customer's `custom_raven_bot` link first, then delete that Raven Bot
  and its Raven User (`spectrum_ps.raven_bots.delete_party_bot`). Clearing the
  link first is required: Frappe refuses to delete a Raven Bot that a Customer
  still links to. If the bot does not exist, a leftover bot Raven User with its
  name is still removed.
- If the Raven User cannot be deleted because messages the bot sent still link
  to it (`Raven Message.bot`), it is kept but disabled; a later Customer with the
  same name reuses it.

## Realtors

Realtors are their own doctype, `Realtor` (module `spectrum_ps`, IDs
`RLT-#####`), not Customers. Fields: `realtor_name`, `mobile_no` (required,
unique, normalised to `+<code><digits>` on save, so one Realtor per number),
`email_id` (the default email) and `email_ids` (child table `Realtor Email`,
every email the realtor has used). On save, blank and duplicate emails
(ignoring case) are dropped, the default email is kept in the list, and the
first listed email becomes the default when none is set. `raven_bot` and
`active_sales_order` are read-only and maintained by the app.

A Sales Order's parties are its `customer` plus every Realtor linked in the
`custom_other_linked_customers` table (label "Realtors", child doctype
`Sales Order Linked Customers`). Each row has `link` (the Realtor),
`realtor_name` and `mobile_no` (fetched), `email_id` and `realtor_information`. `email_id` is
the email to use for that realtor on that order; it defaults to the Realtor's
`email_id` when left empty. `get_sales_order_realtor_emails` returns them.

Everyone on a Sales Order is in one group conversation: the Customer and each
Realtor has their own Raven Bot in the ticket channel and their own active
Sales Order. The helpers in `spectrum_ps/messaging.py` work on both doctypes:
parties are `(doctype, name)` pairs (`get_sales_order_parties`), and
`get_party_sales_order_names`, `is_sales_order_party`,
`set_active_sales_order` and `get_active_sales_order_for_party` read the
right field per doctype (Customer `custom_active_sales_order` /
`custom_raven_bot`, Realtor `active_sales_order` / `raven_bot`). A realtor
usually has several open tickets, so their active Sales Order decides which
ticket an inbound WhatsApp message belongs to. Unlike a Customer, a Realtor's
active order changing posts no "active channel changed" System messages.

`Realtor.after_insert` (controller) creates a Raven Bot named after the Realtor
ID (for example `RLT-00001`; bot names stay neutral and the "(Realtor)" label
belongs in the UI), links it in `raven_bot` and syncs its Raven User name. An
existing bot with that name is reused. Renaming `realtor_name` resyncs the
Raven User. `Realtor.on_trash` clears `raven_bot` and then deletes the bot and
its Raven User. Realtor bots are created and deleted through the same
`spectrum_ps.raven_bots` helpers as Customer bots, so a leftover Raven User is
reused or cleaned up the same way (see "Customer and Raven Bot").
A Realtor still linked from a Sales Order cannot be deleted.

`Customer Message Inbound Queue.sender` and
`Customer Message Outbound Queue.recipient` are Dynamic Links
(`sender_type` / `recipient_type`, default `Customer`), so they can point at a
Customer or a Realtor.

## Sales Order and Ticket

`Sales Order.before_validate` calls
`spectrum_ps.spectrum_ps.doc_events.sales_order.before_validate`.

- Populate `custom_ticket_type` with a JSON-encoded list of each row's
  `item_name`. If `items` is not a list, the field is set to an empty JSON
  array. This runs before validation on inserts and saves.

`Sales Order.after_insert` calls
`spectrum_ps.spectrum_ps.doc_events.sales_order.handle_sales_order_create`.

- Create or reuse a Raven Channel in the `Customer communications` workspace
  named after the Sales Order, then link it to `custom_raven_channel`.
- Add the users from `spectrum_ps.chat.auto_members.get_ticket_chat_auto_add_users`
  (the single `Spectrum PS Ticket Settings` document) to the channel:
  - every user in `users_to_add_to_chat_channels`, and
  - if `add_all_administrators` is enabled, every user with the `Administrator`
    or `System Manager` role, except technicians (users with the `Technician`
    role; a `Technician` record without the role does not count). A technician
    listed in the table is still added.
  User IDs are de-duplicated and existing channel members are skipped. Disabled
  users and users without a `Raven User` record are skipped and logged as
  warnings; added users are logged.
- Require a Customer. For the Customer and each linked Realtor: if they have no
  active Sales Order, link this one. If another active order is linked, replace
  it unless `KEEP_ACTIVE_TICKET_AS_ACTIVE_ON_NEW_TICKET` is enabled and that
  order is still active (not cancelled and not `Closed`/`Cancelled`).
- Ensure the Customer and each Realtor have a Raven Bot, creating/linking one if
  necessary (`create_customer_bot` / `Realtor.ensure_raven_bot`), and add those
  bots to the Sales Order channel as members.
- Queue the welcome WhatsApp template to the Customer and each realtor after the
  transaction commits.

`Sales Order.on_update` and `Sales Order.on_update_after_submit` call
`spectrum_ps.spectrum_ps.doc_events.sales_order.update_sales_order`. The ticket
workflow keeps tickets submitted, so status changes on a submitted ticket arrive
through `on_update_after_submit`; submitting a draft runs `on_update`.

- Compare the ticket status before save with the new status. If it has not
  changed, skip status-transition notifications and cleanup.
- On transition to `Completed`, queue the completion WhatsApp template to the
  Customer and each realtor.
- On transition to `Assigned`, create an in-app alert for the assigned
  technician. The handler uses `doc.flags.assigned_to` when set, otherwise the
  first user in the Sales Order's `_assign` value. If no assignee is found, it
  logs and skips the alert.
- On transition to `Accepted`, queue the technician assignment WhatsApp template
  to the Customer and each realtor if the Sales Order has an assignee, naming
  the most recently assigned technician. Its de-duplication key includes the
  technician, so when a ticket is rejected and accepted by a different
  technician, that acceptance is announced too. Otherwise log and skip.
- The welcome, technician-accepted and completion templates each have a realtor
  version (see "WhatsApp Template IDs"), worded for the
  realtor on the ticket, with `realtor_name` and the order's `customer_name`.
  While a realtor template ID is empty, realtors get the customer template with
  their own name as `customer_name`. The realtor welcome template's "Show more"
  button (`btn_realtor_greet_show_more`) gets the same ticket-details reply as
  the customer's (`btn_order_greet_show_more`).
- The welcome, technician-accepted and completion notifications each post a
  System message in the ticket channel naming the notification and its
  recipients, e.g. `WhatsApp notification "Ticket completed" sent to Ann Lee
  (Customer), Jane Doe (Realtor).` These System messages are never forwarded to
  WhatsApp.
- On transition to `Closed`, post a System message in the ticket channel saying
  the ticket is closed and the channel is inactive.
- On transition into `Cancelled`, `Completed`, `Paid` or `Closed`, attempt to remove
  assigned technicians from the Sales Order's Raven Channel. Only active ToDo
  assignments for users with the `Technician` role and a Raven User record
  are eligible (a Technician record without the role does not count), except
  users with the `System Manager` role, who keep the chat even when they
  assigned themselves as technician (same rule as ToDo cancellation). Missing channels/members are skipped; individual removal
  errors are logged.

`Sales Order.on_update` and `Sales Order.on_update_after_submit` also call
`spectrum_ps.spectrum_ps.doc_events.sales_order.sync_sales_order_realtors`.

- Compare linked realtors before and after save (skipped for new orders, which
  `after_insert` handles). Skip if the order has no existing Raven Channel.
- For each added Realtor, ensure their Raven Bot and add it to the channel. If
  the ticket is active and the realtor has no active Sales Order, link this one.
- For each removed realtor, remove their bot from the channel and clear their
  active Sales Order if it pointed at this order.

`Sales Order.on_trash` calls
`spectrum_ps.spectrum_ps.doc_events.sales_order.handle_sales_order_remove`.

- Delete the linked Raven Channel if it exists. Missing channel links or
  already-deleted channels are logged and skipped.

The ticket Number Cards in `fixtures/number_card.json` (`New Ticket`,
`Ongoing Ticket`, `Completed`) count only draft and submitted Sales Orders
(`docstatus != 2`). Cancelled tickets are shown as "Deleted" in the admin UI
and are left out of these counts. `Completed` counts tickets in `Completed`,
`Paid` and `Closed`.

The only shipped Dashboard is `Spectrum PS Dashboard SalesOrder`
(`fixtures/dashboard.json`). Frappe's desk boot checks the cards and charts of
every Dashboard for each user, so a Dashboard that links a missing Number Card
or Dashboard Chart logs a "not found" Error Log on desk loads. The old
Helpdesk-era `Spectrum PS Dashboard` (cards `New Tickets`, `Ongoing Tickets`,
`Resolved`, `New Customers`; charts `Tickets Over Time`, `Tickets by Status`)
did exactly that; the `remove_helpdesk_dashboard` patch deletes it on migrate.
The admin UI reads Number Cards by name and never uses a Dashboard record.

Every transition of the `Track status` workflow (`fixtures/workflow.json`) has
`allow_self_approval: 1`, so the user who created a ticket can also move it
(for example Assign or Cancel it, which the admin UI's Delete does first).
Frappe skips field defaults when it imports fixtures, so a transition without
the field is stored with self approval off and fails with "Self approval is
not allowed" for the ticket's owner. Keep the field on any new transition;
`test_deployment_integrity` checks it against `deployment_ground_truth.json`.

## Payments and Paid Tickets

`Payment Entry.on_submit` calls
`spectrum_ps.spectrum_ps.doc_events.ticket_payment.on_payment_entry_submit`, and
`Sales Order.on_update` and `Sales Order.on_update_after_submit` call
`spectrum_ps.spectrum_ps.doc_events.ticket_payment.on_sales_order_update`.

- The `Track status` workflow only allows `Completed -> Paid` (action
  `Payment`), so a ticket moves to `Paid` as soon as it is `Completed` and paid
  for, whichever happens last.
- On submit of a Payment Entry that receives money from a Customer, find the
  tickets it is for: Sales Orders it references directly, and Sales Orders on
  the items of Sales Invoices it references. On a ticket's transition into
  `Completed`, check that ticket.
- Each check runs as a background job after the transaction commits
  (`move_ticket_to_paid_if_ready`). It does nothing unless the ticket is
  currently `Completed`, a submitted Payment Entry references the ticket or one
  of its invoices, and the ticket has at least one submitted, non-return Sales
  Invoice with no submitted invoice left with an outstanding amount. A partial
  payment therefore waits for the rest.
- When those hold, apply the `Payment` workflow action as the configured
  System Manager user (`spectrum_ps_system_manager`), so workflow rules still
  apply, and post a System message in the ticket channel. Errors are logged
  and the ticket is left as it was.
- Admins can still apply `Payment` by hand. Cancelling a Payment Entry does not
  move a ticket out of `Paid`.
- A `Paid` ticket's chat stays open, since customers often still write after
  paying. Once the customer agrees, a System Manager applies `Close`
  (`Paid -> Closed`, the only way into `Closed`). `Closed` is the final state
  and ends the conversation (see "Inactive chats" below).
- `Sales Order.before_save` and `Sales Order.before_update_after_submit` call
  `spectrum_ps.spectrum_ps.doc_events.ticket_payment.stamp_paid_on`. When a
  ticket enters `Paid` (by the automatic move or by hand), it stores the time in
  the read-only `custom_paid_on` field ("Paid On"). Saving a ticket that is
  already `Paid` keeps the original time, and the field is kept as history once
  the ticket moves on to `Closed`. Tickets that were `Paid` before this field
  existed have no time stored, so they get no aging email.
- `Sales Order Paid Aging` (see "Email Notifications") uses that time to email
  System Managers about tickets left in `Paid` for over a day.

## ToDo Assignments

`ToDo.after_insert` calls
`spectrum_ps.spectrum_ps.doc_events.todo.add_assigned_user`.

- Only process ToDos referencing a Sales Order and having an assignee.
- Require the assignee to have a Raven User, and require the Sales Order to
  exist and have both a Customer and Raven Channel. Missing prerequisites raise
  an error, preventing the assignment from completing.
- If the ticket status is `New` or `Reopened`, change it to `Assigned`.
- Add the assignee to the Sales Order's Raven Channel.
- The handler currently contains a TODO to prevent multiple people from being
  assigned to one Sales Order; do not assume it enforces a single assignee.

`ToDo.before_save` calls
`remove_assigned_user_on_cancel`. If a ToDo's status is `Cancelled`, remove its
assignee from the linked Sales Order Raven Channel. Users with the
`System Manager` role are kept in the channel.

`ToDo.on_trash` calls `remove_assigned_user_on_trash`. If the ToDo is not
already `Cancelled`, remove its assignee from the linked channel before
deletion. Removal is skipped if the assignee is not a Raven User, the Sales
Order has no channel, or the assignee is no longer a member of the channel
(technicians are already removed on `Completed`/`Paid`/`Closed`/`Cancelled`
while their ToDo stays open, and staff can remove people from the chat member
dialog). System Manager users are retained. If Raven still fails to remove the
member, the error is written to the Error Log and the ToDo save (and any ticket
status change or unassignment around it) goes ahead.

## WhatsApp Template IDs

Every WhatsApp template the app sends is configured on the site, not in the
code: the "Twilio WhatsApp Templates" section of `Spectrum PS Ticket Settings`
has one Data field per template, holding its Twilio Content SID (`HX...`).
Each Twilio account (e.g. the production sub-account) has its own IDs. The
fields have no defaults and are not mandatory.

- Customer templates: ticket received, technician accepted, ticket completed,
  invoice created, payment received, and the reach-out message (closed 24-hour
  window). `spectrum_ps.config.twilio_templates.get_template_id` reads a field
  at send time; when it is empty it logs an Error Log "WhatsApp template not
  configured: <label>" and that notification is not sent (and no System message
  is posted for it).
- Realtor versions (ticket received, technician accepted, ticket completed) are
  optional: empty means realtors get the customer template, and nothing is
  logged.
- The reach-out template is only needed when Twilio says the 24-hour window is
  closed, so an empty one is logged then (from
  `integrations.twilio.send_message_with_fallback`), and that message is not
  delivered.
- The meta repo's `scripts/check-frappe-settings.sh` flags empty template
  fields.

## Raven Messages and WhatsApp

`Raven Message.before_insert` calls
`spectrum_ps.spectrum_ps.doc_events.raven_message.validate_outbound_whatsapp`.

- Ignore inbound WhatsApp webhook messages, bot messages, message types other
  than Text, Image and File (System and Poll messages are never forwarded),
  messages without a channel, and Text messages with empty text.
- For eligible messages in a Sales Order channel, reject the message if the
  Customer has a different `custom_active_sales_order`. Realtors never block a
  message. A message in a non-Sales-Order channel is not subject to this Sales
  Order check.

`Raven Message.after_insert` calls `send_outbound_whatsapp`, and
`Raven Message.on_update` calls `send_outbound_whatsapp_attachment`.

- Apply the same webhook, bot, message-type and channel exclusions.
- Raven inserts an upload as a File message without its file and attaches the
  file in a later save. `after_insert` therefore sends Text messages and any
  Image/File message that already has its file; `on_update` sends an Image/File
  message when its file is set for the first time. A message with neither text
  nor file is not sent.
- For an eligible Sales Order channel message, queue delivery to the Customer
  and to every linked realtor after commit. The Customer's active order is set
  to this order if none is set. Each realtor's active order is switched to this
  order, so their reply comes back to the channel that last messaged them.
  Text is stripped from Raven's HTML representation and the
  sender's first name and chat role are prepended as `*Name (Technician)*:` or
  `*Name (Administrator)*:` (see "Chat Sender Roles"; staff with neither role
  get just `*Name*:`). The closed-window template's `agent_name` is the same
  label. An attachment without a caption is sent with just `*Name (Role)*`.
- Replies: when the staff message is a Raven reply (`is_reply` with
  `linked_message`), a quote line `> Name: text…` (the original's sender, as
  `Name (Customer)` / `Name (Realtor)` for a bot or `Name (Technician)` /
  `Name (Administrator)` for staff, and its text cut to 80
  characters, or "📷 Photo" / "📎 File") goes between the sender line and the
  text. Twilio cannot send a WhatsApp reply that quotes a message itself, so
  the quote is part of the text. The closed-window template carries the text
  without the quote.
- Images and files are sent as a WhatsApp attachment (`media_url`). Twilio
  fetches the file itself: public files are linked directly; private files (all
  Raven uploads) get a random token, valid for 7 days, served by
  `spectrum_ps.api.whatsapp_media`. When the 24-hour window is closed, only the
  reach-out template is sent, with the caption and "(sent an image)" / "(sent a
  file)" as its message. The attachment is held in the cache per recipient for
  as long as its link works (7 days). When the recipient taps the template's
  continue button (`btn_reach_out_continue`), `send_pending_attachments` sends
  every held attachment as a normal WhatsApp message.
- Delivery is performed asynchronously. The jobs take the recipient's name and
  `party_doctype` (`Customer` or `Realtor`) and read `mobile_no` from that
  doctype. Missing phone numbers, attachments that cannot be shared and Twilio
  failures are recorded in the error log; a cache key per message and
  recipient (doctype and name) prevents duplicate delivery.
- Every message sent (free-form or template fallback) is logged as a
  `Customer Message Outbound Queue` row with status `Sent`, its Raven message
  and its Twilio SID (`message_sid`), so a WhatsApp reply to it can be linked
  to the Raven message (see the webhook below).
- A message is rejected before insertion when the Customer already has a
  different active Sales Order, so the after-insert delivery does not override
  an existing different active order.
- Inactive chats: tickets with ticket status `Cancelled` or `Closed`, and
  cancelled Sales Orders (docstatus 2) (`CUSTOMER_MESSAGE_EXCLUDED_TICKET_STATUSES`).
  `Paid` tickets are still active chats. A staff message in an inactive ticket's
  channel is kept in Raven but is not sent to WhatsApp; instead a System message
  is posted in the channel saying the ticket is Closed/Cancelled and the channel
  is inactive. WhatsApp messages from the customer or realtors are routed to
  another active ticket of theirs, or answered with the "no active orders" reply.
- When a ticket becomes inactive (status changes to `Closed` or `Cancelled` in
  `update_sales_order`, or the Sales Order is cancelled: `Sales Order.on_cancel`
  calls `sales_order.release_active_ticket`), every Customer and Realtor whose
  active Sales Order is that ticket is moved right away to their next active
  ticket (the most recently modified, as `get_active_sales_order_for_party`
  picks), or to none. Errors are logged per party.

`Sales Invoice.on_submit` calls
`spectrum_ps.spectrum_ps.doc_events.sales_invoice.on_sales_invoice_submit`.

- Skip return invoices. Otherwise, find the first invoice item linked to a
  Sales Order and queue the WhatsApp invoice template to the invoice's Customer
  (by Customer ID) with a PDF download link that opens without a login. The
  link carries a Frappe Document Share Key, which expires after System Settings
  "Document Share Key Expiry" (90 days by default). Realtors are not sent
  invoices. If no item references a Sales Order, log and skip. While the
  invoice template ID is empty, log an error and skip.
- Post a System message in the ticket channel noting the WhatsApp notification
  and its recipient.
- Errors while preparing/queuing the message are caught and written to the
  error log; they do not prevent invoice submission.

`Payment Entry.on_submit` also calls
`spectrum_ps.spectrum_ps.doc_events.payment_entry.on_payment_entry_submit`,
after the Paid-ticket check in "Payments and Paid Tickets".

- Only payments received (`payment_type` `Receive`) from a Customer are handled.
- The ticket is a Sales Order the payment references directly, otherwise the
  first Sales Order on a referenced Sales Invoice's items. Without one, log and
  skip.
- Queue the payment received WhatsApp template to the paying Customer
  with `customer_name`, `amount` (formatted in the paid-from currency),
  `order_id` and `payment_link`, a PDF link to the Payment Entry that opens
  without a login (Document Share Key). Realtors are not sent payments. While
  the template ID is empty, log an error and skip.
- Post a System message in the ticket channel noting the WhatsApp notification
  and its recipient.
- Errors while preparing/queuing the message are caught and written to the
  error log; they do not prevent the payment from being submitted.

`Raven User.after_insert` and `Raven User.on_trash` manage membership in the
`Customer communications` Raven Workspace via
`spectrum_ps.spectrum_ps.doc_events.raven_user`.

- On creation, skip bots, disabled users, and non-System Users when linked to a
  Frappe User. Skip if the workspace is absent or membership already exists;
  otherwise create a non-admin workspace member.
- On deletion, delete matching workspace-member rows.
- These handlers catch and log errors rather than raising them to the Raven
  User operation.

## Failed Email Alerts

`extend_doctype_class` adds `spectrum_ps.overrides.email_queue.SpectrumEmailQueue`
to the core `Email Queue` controller (ahead of it in the MRO), which adds the
reason to Frappe's "Failed to send email with subject: ..." alert.

- Frappe inserts that Notification Log (type `Alert`, `document_type`
  `Email Queue`, `document_name` the queue) before it writes status `Error` and
  the traceback, and it writes them with `frappe.db.set_value`, so no
  `doc_events` fire. The extension wraps `update_db`, the one call that carries
  both the new status and the error.
- When `update_db` sets status `Error` with an `error`, the newest Alert linked
  to that queue gets ` Error: <message>` appended to its `subject` and `title`
  in the same transaction. The message is the last traceback line without the
  exception class (for example `Not allowed to print cancelled documents`),
  HTML stripped and cut to 300 characters.
- Frappe's subject text is not matched. Older alerts, alerts of other queues,
  and retryable failures (status back to `Not Sent`) are left alone, and an
  alert that already ends with the error is not changed again.
- The Notification email Frappe sends on insert (when the user has Alert
  emails on) goes out before the error is added, so it still lacks it.
- Errors in this step are logged to Error Log and never block Frappe's status
  write.

## Installation and Migration

Before any fixtures load, the app widens the core `Notification.subject`
field to 500 characters (`setup_notification_subject_length`), because the
Jinja subjects in `fixtures/notification.json` exceed the default 140. It adds
a `length` Property Setter and runs `updatedb` so the database column is
altered too; a Property Setter alone does not change the column. Frappe
imports fixtures after `after_install` on install but before `after_migrate`
on migrate, so this runs in `after_install` and in `before_migrate`. A length
already set higher (for example via Customize Form) is left alone.

Both `after_install` and `after_migrate` call `spectrum_ps.setup.run_setup`.
This setup is intended to be repeatable:

- Ensure the app's `Technician` and `Spectrum PS User` roles exist.
- Give every existing System Manager (other than Administrator) the missing
  `SYSTEM_MANAGER_COMPANION_ROLES`, as the User hook above does for new saves.
- Before adding Technician custom permissions on Sales Order, Raven Channel,
  Raven User, Raven Workspace Member, and Customer, copy any standard role
  permissions not already overridden into `Custom DocPerm`. Frappe uses
  `Custom DocPerm` rows in place of standard `DocPerm` rows for a DocType once
  custom permissions exist, so this preserves the existing role access.
- Ensure the ERPNext `All Item Groups` root exists before fixtures import the
  app's `Services` Item Group and dependent Item records.
- Add `TKT-.YYYY.MM.-.###` to the Sales Order naming-series options and make it
  the default, retaining other configured series as alternatives.
- Create the public Raven Workspace `Customer communications` if the Raven
  DocType is installed and the workspace does not already exist. If Raven is
  not installed yet, workspace creation is skipped for a later migration.

Patches (`patches.txt`, run once each by `bench migrate`):

- `remove_customer_rating_field` deletes the old `Customer-rating` Custom Field.
- `resync_party_bot_names` makes sure every Realtor has a linked Raven Bot and
  resyncs the Raven User names of all Realtor and Customer bots, so a bot whose
  Raven User still carried its ID (`RLT-00005`) shows the realtor's name. Errors
  for one party are written to the Error Log and the rest continue.

## WhatsApp Webhook

`spectrum_ps.api.whatsapp_webhook` (guest, Twilio-signed) resolves the sender's
number to the Customer and/or Realtor with that `mobile_no`. For each (Customer
first) it picks their active Sales Order (or their most recently modified
active order they are a party to); the first one with an active order is the
sender. It makes sure their Raven Bot is in that order's channel and posts the
message through that bot. The inbound queue row records the sender's doctype.

- The `X-Twilio-Signature` is checked first (skipped in `developer_mode`)
  with `twilio_auth_token` from site config, which must be the Auth Token of
  the Twilio account that owns the WhatsApp number (a sub-account has its
  own). The signed URL is rebuilt from `X-Forwarded-Proto`, then
  `X-Forwarded-Host` or `Host`, plus the path and query string; the same URL
  with the other scheme (http/https) is tried too, so a TLS proxy that does not
  send `X-Forwarded-Proto` still works (a warning goes to `spectrum_ps.log`).
- A rejected call returns 403 "Invalid Twilio signature" and writes an Error
  Log "Twilio webhook rejected" (deferred, since the request rolls back) with
  the reason, the URLs tried, the proxy headers, the request's `AccountSid`
  against the site's `twilio_account_sid`, and the parameter names. It never
  holds the token, the signature or the message's values.

- A message with neither text, attachments nor a location is ignored.
- Reactions never reach the webhook (Twilio does not forward them), and
  WhatsApp does not offer live location to business accounts.
- A shared location (`Latitude`/`Longitude`, plus `Label` and `Address` for a
  place pin) is posted as a Text message: `📍 Label, Address` (or "Location")
  and a Google Maps link. The inbound queue row's message holds the same in
  plain text.
- A reply (`OriginalRepliedMessageSid`) is posted as a Raven reply
  (`is_reply`, `linked_message`) to the Raven message the original became or
  was sent from, found by SID in the inbound queue (`message_sid`) or the
  outbound queue (`message_sid`), when that message is in the same channel.
  Otherwise (e.g. a reply to a template notification) the original's text is
  fetched from Twilio and posted as a blockquote above the reply's text. Only
  the first posted message carries the reply.
- Each attachment (`NumMedia`, `MediaUrl<n>`, `MediaContentType<n>`) is
  downloaded from Twilio with the account credentials, saved as a private File
  named `whatsapp-<MessageSid>-<n>.<ext>`, and posted as its own Raven Image or
  File message, attached to that message. The first one carries the text as its
  caption; text with no attachments is one Text message. A failed download is
  logged and the text is posted with a note that attachments could not be
  received.
- The posted messages are then relayed to the WhatsApp of everyone else on the
  order, as a group: a Realtor's message goes to the Customer and the other
  Realtors, and the Customer's message goes to every Realtor. They are labelled
  `*Name (Realtor)*:` or `*Name (Customer)*:` by the sender's doctype, using
  `customer_name` or `realtor_name`. Recipients get the same delivery job, attachment handling and
  24-hour-window template fallback as staff messages. A reply is relayed with
  the same `> Name: text…` quote line as staff replies (or the fetched
  original text). A location is relayed as a WhatsApp location pin
  (`PersistentAction=geo:<lat>,<lng>|<address>`) named
  `Name (Customer): <place>`; templates cannot carry a pin, so the
  closed-window template says "shared a location: <place>: <maps link>".
  Each realtor recipient's
  active order is switched to this order. The customer is skipped when a
  different order is their active one. Relay errors are logged and do not fail
  the webhook.
- Quick-reply button taps (`ButtonPayload`) are answered directly in the
  webhook reply instead of being posted to the channel. "Show more" on the
  greeting (`btn_order_greet_show_more`) replies with the sender's active (else
  latest) ticket: ticket ID, status, services, full address, request date, and,
  when set, the technician's name and the order notes (cut to 300 characters).
  The status reads `Received` for `New` and `Assigned` and `Technician assigned`
  for `Accepted`; the technician is left out while the ticket is `New`,
  `Assigned` or `Cancelled`, since customers are only told about the technician
  once they accept. The wording is in `config/free_form_messages.py`.

## Failed API Call Logging

Frappe writes an Error Log only for 5xx errors, so a 4xx (PermissionError,
ValidationError...) from a whitelisted method used to leave just a status line
in the web log. The `after_request` hook `request_logging.after_request` logs
every `/api/` response with a 4xx status: the method, status, exception type,
messages, traceback when the response has one, user and client IP.

- Guest calls to this app's methods (`/api/method/spectrum_ps.*`, e.g. the
  WhatsApp webhook, Contact Us) get an Error Log "API call failed: <method>
  (<exception>)", inserted deferred because the request was rolled back. 404
  and 429 go to the file only.
- Everything else (signed-in users, who see the message in the UI, and other
  apps' methods) goes to `spectrum_ps.log` only.
- A request whose method already logged its failure sets
  `frappe.flags.spectrum_ps_api_error_logged` and is not logged again.

## Sales Order Creation API

`spectrum_ps.api.create_sales_order` (logged in, POST) replaces the Sales Order
creation that used to live in the FastAPI service (spectrum-ps-api), which now
calls it. Everything runs in one request, so a failure rolls back the Customer,
Address and Sales Order together.

- Uses `customer` if given, otherwise creates one from `customer_details`.
  Phone numbers are normalised; an existing Customer with that mobile number
  (normalised or as sent) is an error. Only `customer_name`, `customer_type`,
  `email_id` and `gender` are copied to the new Customer, and `customer_name`
  falls back to `first_name last_name`. ERPNext creates the primary Contact
  from the mobile number and email; one is created here only if it did not.
- A valid `customer_details.email_id` (or `email`) is stored as the Sales
  Order's `contact_email`, also for an existing customer. Emails about the order
  (the `Sales Order Created` / `Sales Order Completed` Notifications) go to that
  address, not to the customer's older contact email.
- `customer_address: "custom"` creates an Address from `custom_address` linked to
  the Customer.
- `realtor` may be a Realtor ID, realtor details, or a list of either. Details
  use the FastAPI shape (`realtorName`, `realtorCell`, `realtorEmail`) or Realtor
  keys (`realtor_name`, `mobile_no` or `phone`, `email_id`). A realtor is matched
  to an existing Realtor by mobile number (normalised or as sent); a new email
  is added to that Realtor's `email_ids`. Otherwise a Realtor is created, which
  needs a name. The row's `email_id` is the email sent for this order (or the
  Realtor's default when none was sent), and the details sent are stored as
  `realtor_information`. Duplicate Realtors are skipped. Realtors are written
  without a permission check; the Sales Order insert in the same request checks
  permissions and rolls them back on failure.
- `spectrum_ps.api.get_or_create_realtor` (logged in, POST) applies the same
  find-or-create rules to one realtor and returns its row. The admin UI uses it
  when creating a ticket. It requires create permission on Realtor.
- The Sales Order is created with priority `Low`, ticket status `New`, notes
  from `order.notes` or `order.custom_notes`, and a delivery date 7 days after
  the transaction date when not given.

## Realtime Events for the Apps

`spectrum_ps/handlers.py` publishes the socket.io events the admin and
technician apps listen to, instead of Frappe's `list_update` and Raven's own
events. Each is sent to individual users (Frappe's per-user room) after the
transaction commits, and a failure is only logged.

- `spectrum_ps:ticket_updated` (`ticket_id`, `event`, `status`, `docstatus`,
  `modified`, `channel_id`, `customer`, `assigned_to`): on Sales Order
  `after_insert`, `on_update`, `on_update_after_submit`, `on_cancel` and
  `on_trash`, and on ToDo `after_insert`, status change and `on_trash` for a
  Sales Order (`event` is `assignment`). Sent to enabled System Managers, the
  real users in the ticket's channel and its assignees; for a ToDo, also the
  (un)assigned user.
- `spectrum_ps:chat_message` (`event` created/updated/deleted, `ticket_id`,
  `channel_id`, `message_id`, `sender`, `message_details`): on Raven Message
  `after_insert`, `on_update` (edits and attached files; skipped during
  insert) and `on_trash`, only in ticket channels. `message_details` holds the
  message fields the apps map. Sent to the channel's real users and System
  Managers.
- `spectrum_ps:ticket_channel_membership` (`event` added/removed, `ticket_id`,
  `channel_id`, `user`): on Raven Channel Member `after_insert` / `on_trash` in
  a ticket channel, sent to that user only. Customer and realtor bots are
  skipped.

## Chat Sender Roles

`spectrum_ps/chat/sender_roles.py` decides the role staff are shown with in a
ticket's chat. The admin app, the technician app, the chat members dialog and
WhatsApp all use it, so a person has the same label everywhere:

- Technician (has the `Technician` role; a Technician record alone does not
  count): `Name (Technician)`.
- Administrator or System Manager role, or the Administrator user:
  `Name (Administrator)`.
- Both: `Name (Technician)` on tickets they are assigned to, otherwise
  `Name (Administrator)`. Assigned means an open or closed (not cancelled)
  ToDo on the Sales Order, so it follows assign and unassign at once.
- Neither: Staff, shown with no role.
- Customers and realtors write through their bot and are labelled
  `Name (Customer)` / `Name (Realtor)` from the linked Customer or Realtor.

`spectrum_ps.chat.sender_roles.get_sender_roles` (GET or POST, `channel_id`,
`users` as a JSON list; needs read on the Raven Channel) returns
`{user: "Technician" | "Administrator" | null}` for the chat apps. A channel
that is not a ticket's has no assignments, so someone with both roles is
Administrator there.

## Ticket Chat Members (Admin App)

`spectrum_ps/chat/members.py` backs the admin app's conversation details
dialog. All three calls take the ticket's `channel_id` and throw unless it is
the `custom_raven_channel` of a Sales Order.

- `get_members` (GET, needs read on the Raven Channel): the channel's members
  with a `role`: `Customer` or `Realtor` for a party's bot (name from the
  Customer/Realtor, found by `custom_raven_bot` / `raven_bot`), otherwise
  `Technician`, `Administrator` or `Staff` by the "Chat Sender Roles" rule
  (someone with both roles is `Technician` only if assigned to the ticket). Sorted by role, then name. `removable` is
  true only for people (never bots) and only when the caller may manage
  members.
- `get_addable_users` (GET) and `add_members` (POST): enabled Raven Users that
  are people (not bots), members of the channel's Raven Workspace, and not in
  the channel yet. Adding inserts the Raven Channel Member rows without
  Raven's channel-admin check and posts one "added" system message, like
  Raven's own `add_channel_members`.
- `remove_member` (POST): deletes the person's Raven Channel Member row.
- Adding and removing need a role in `MANAGE_TICKET_CHAT_MEMBERS_ROLES`
  (`logic_config.py`, System Manager and Sales Manager) and write on the Sales
  Order. Technicians can write Sales Orders, which is why the role check
  exists.
- Customer and realtor bots can't be added or removed here. They are in the
  chat because they are on the ticket, and WhatsApp relaying, the active
  ticket and emails follow the Sales Order, not the channel. Change the
  ticket's customer or realtors instead (`sync_sales_order_realtors`).
- Assigning a technician still adds them through the ToDo hook, so a removed
  technician who is assigned again rejoins the chat.
- `get_my_membership` (GET, needs read on the Raven Channel): whether the
  current user is in the chat. If not, `reason` is `technician` (they have the
  Technician role, so the administrators auto-add rule left them out, or they
  left when unassigned or the ticket was done) or `not_added` (not auto-added
  when the ticket was created, or removed since). `can_join` is true for a role
  in `JOIN_TICKET_CHAT_ROLES` (`logic_config.py`, System Manager; also the
  Administrator user) unless `join_blocked` explains why not: no or disabled
  Raven User, not in the channel's Raven Workspace, or no write on the Sales
  Order. The admin app disables its message box for non-members and shows a
  banner with this reason and how to join.
- `join_chat` (POST): adds the current user to the chat, with the same checks
  as `can_join`, and posts the usual "added" system message.

## Auto-added Ticket Chat Members Preview (Admin App)

`spectrum_ps.chat.auto_members.preview_auto_add_users` (GET or POST, needs read
on `Spectrum PS Ticket Settings`) returns who a new ticket's chat would get,
using the same `get_auto_add_candidates` as the Sales Order `after_insert` hook.
Pass `add_all_administrators` and `users` (list of user ids) to preview unsaved
settings; leave both out for the saved ones. `users` entries carry `reasons`
(`manual`, `role`), the auto-add `roles` the user has, and `skipped`
(`disabled` / `no_raven_user`, else null). `excluded` lists administrators the
role rule leaves out because they are technicians. The admin app's Settings
page shows this list live under the chat settings.

## Email Notifications

The Notification fixtures (`fixtures/notification.json`) send the order emails.
Customer emails go to the order's `contact_email`. `Sales Order Created -
Realtor` and `Sales Order Completed - Realtor` send realtor-worded emails to the
`email_id` of each row in the Sales Order's realtors table
(`custom_other_linked_customers`), which is the email given for that order.
Invoices and payment confirmations go to the customer only.

The email Notifications leave `sender` and `sender_email` empty, so Frappe
sends them from the site's Email Account marked "Default Outgoing" (its name
and email address become the From). The logged-in user doesn't change the
sender. The Reply-To is that account's "Reply-To" addresses if any are set,
otherwise the From address, and it's left out when the account has
"Add Reply-To header" turned off. To change the sender or Reply-To, edit the
default outgoing Email Account on each site. Don't set them in the fixtures:
migrate re-imports the fixtures with force and would overwrite them. A site
with no default outgoing Email Account sends no notification emails.

`Sales Order Aging` is a `Days After` Notification (3 days after `creation`)
that emails users with the `System Manager` and `Administrator` roles when a
ticket is still unassigned. Frappe's daily scheduler job
(`trigger_daily_alerts`) picks it up, so it only runs on sites with the
scheduler enabled, and it looks only at tickets created exactly 3 days earlier
(one reminder per ticket, not a repeating one). Its Python condition matches
tickets that are not cancelled (`docstatus < 2`), still have ticket status
`New`. That status means unassigned: assigning a technician (ToDo insert) moves
a `New` ticket to `Assigned`. The condition can't read `_assign` (Frappe's
condition evaluator refuses fields that start with `_`) or query the database
(Notification conditions only get `doc`, `nowdate` and `frappe.utils`).

`Sales Order Paid Aging` is a `Minutes After` Notification (1440 minutes, so
24 hours, after `custom_paid_on`) that emails users with the `System Manager`
and `Administrator` roles when a ticket is still `Paid` a day after it became
`Paid`. Frappe's offset job (`trigger_offset_alerts`, every 5 minutes, scheduler
must be enabled) sends it up to 5 minutes after the day is up, once per entry
into `Paid`. Its Python condition matches tickets that are not cancelled
(`docstatus < 2`) and still have ticket status `Paid`, so a ticket closed within
the day gets nothing.

## Related Behavior Outside Document Hooks

- `spectrum_ps/messaging.py` selects active Sales Orders for Customer and
  Realtor messages, excluding cancelled orders and ticket statuses `Cancelled`
  and `Closed`, so a party's active ticket never falls back to a Closed one.
  If no valid active order remains, it clears the party's stale active-order
  link.
- Ticket statuses used by assignment and technician cleanup are centralized in
  `spectrum_ps/config/logic_config.py`. Consult those constants when changing
  what counts as an inactive or assignable ticket.
- Deployment fixtures and the editable expected-deployment list are maintained
  in `spectrum_ps/fixtures/` and `spectrum_ps/deployment_ground_truth.json`.
- Frappe imports fixture files in alphabetical filename order. Number
  dependency-sensitive fixtures so linked records load first (for example,
  Item Group, Skill, Item, Price List, then Item Price). Deployment integrity
  checks and CI summaries locate records by their `doctype` values, not assumed
  filenames.
