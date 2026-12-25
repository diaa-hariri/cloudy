def after_migrate():
	from cloudy_flow import flow

	flow.ensure_tables()
