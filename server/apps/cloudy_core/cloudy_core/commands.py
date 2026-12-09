"""Operator commands: `bench --site <site> cloudy-invite <email> [--admin]`.

Creates an invitation and prints its single-use link on the operator's terminal (the first platform
administrator is created this way). Nothing is logged.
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


commands = [cloudy_invite]
