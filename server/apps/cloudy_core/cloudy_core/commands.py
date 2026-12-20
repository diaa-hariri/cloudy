"""Operator commands, run from the server's shell (whoever runs them already controls the server):

    bench --site <site> cloudy-invite <email> [--admin]          an invitation link, printed on the terminal
    bench --site <site> cloudy-admin-two-factor status|required|optional
                                                                 the administrators' 2FA policy (recovery)
    bench --site <site> cloudy-reset-two-factor <email>          remove an account's authenticator (recovery)

The two recovery commands are for an owner locked out of administration (docs/implementation/AUTH.md,
"Administrator lockout recovery"). Each change is audited with the operator as its source. Nothing secret is
printed or logged.
"""

import click
import frappe
from frappe.commands import get_site, pass_context


@click.command("cloudy-invite")
@click.argument("email")
@click.option("--admin", is_flag=True, help="Make the new account a Cloudy administrator.")
@click.option("--no-lens", is_flag=True)
@click.option("--no-drive", is_flag=True)
@pass_context
def cloudy_invite(context, email, admin, no_lens, no_drive):
	from cloudy_core import audit, mail
	from cloudy_core.identity import accounts, invitations

	frappe.init(get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		email = accounts.normalise_email(email)
		doc, raw, _ = invitations.create(
			email, {"lens": not no_lens, "drive": not no_drive}, admin, "Administrator"
		)
		audit.flush()
		frappe.db.commit()
		click.echo(f"Invitation for {email} (expires {doc.expires_at}):")
		click.echo(mail.link("/invite", raw))
	finally:
		frappe.destroy()


@click.command("cloudy-admin-two-factor")
@click.argument("action", type=click.Choice(["status", "required", "optional"]))
@pass_context
def cloudy_admin_two_factor(context, action):
	from cloudy_core import audit
	from cloudy_core.identity import admin_policy

	frappe.init(get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		if action != "status":
			changed = admin_policy.set_required(action == "required", via="operator")
			audit.flush()
			frappe.db.commit()
			click.echo("changed" if changed else "unchanged")
		state = "required" if admin_policy.required() else "optional"
		click.echo(f"Two-factor authentication for administrators: {state}")
	finally:
		frappe.destroy()


@click.command("cloudy-reset-two-factor")
@click.argument("email")
@pass_context
def cloudy_reset_two_factor(context, email):
	from cloudy_core import audit
	from cloudy_core.identity import accounts, admin_policy

	frappe.init(get_site(context))
	frappe.connect()
	try:
		frappe.set_user("Administrator")
		user = accounts.normalise_email(email)
		if not frappe.db.exists("User", user):
			raise click.ClickException("no such account")
		done = admin_policy.reset_account_two_factor(user, via="operator")
		audit.flush()
		frappe.db.commit()
		click.echo(
			"Two-factor authentication removed and every session ended; enrol again after signing in."
			if done
			else "This account does not use two-factor authentication."
		)
	finally:
		frappe.destroy()


commands = [cloudy_invite, cloudy_admin_two_factor, cloudy_reset_two_factor]
