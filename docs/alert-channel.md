# Alert channel

An example of a channel where a bot posts alerts and the fleet handles only a few kinds. The watcher brings in only posts from the alert channel (config `slack.alert_channel_id`, listed in `slack.bot_channels`) that contain a phrase in `slack.channel_filters`, here **Credential Alert** and **New Connection**. Everything else there is ignored at the source. Change the phrases and the steps below to fit your own alerts.

## Credential Alert
The post names an account, an integration, the error and a user id.

1. **Find the user.** Look the user id up in the source your team uses for it (an admin page, a read-only query the fleet is allowed to run). Note their name, email, account and last login.
2. **Check they still need it.** If the user has left the account, add a :white_check_mark: reaction to the alert post and write no card. If they have not logged in for months, say so on the card and let the user decide.
3. **Reachable in Slack?** `slack_search_users` by email, then by full name. A match gets a `slack` draft to their user id. No match gets an `email_new` draft from the user's work mailbox (config `mail.account`).
4. **The message**, in the user's voice, short. Say what breaks in plain terms without overstating it, link straight to the page where they reconnect, and leave out error codes, ids and internal terms.

   > Hi Alex,
   >
   > Your calendar connection stopped working, so new meetings may not show up until you reconnect it.
   >
   > To fix it, go to https://app.example.com/settings/connections and click Reconnect. It takes about a minute.
   >
   > Best,
   > <the user's first name>

5. **One card per alert**, effort quick, with the draft. Found says the account, user, integration, error in plain words, last login, and whether Slack or email and why. If the same user and integration already has an open card, update that card instead.
6. Read the account's `accounts/<slug>/` files first and follow its rules. Add a `work` line to its notes once the user sends.
7. **After the user sends**, add a :white_check_mark: reaction to the alert post with the Slack reaction tool. The guard allows only that emoji, and only in the alert channel.

## New Connection
Only ones made by someone on the user's own team matter (an email in `mail.internal_domains`). One digest line each: the account, its id, who connected it. No card unless the user asks. Others are ignored.
