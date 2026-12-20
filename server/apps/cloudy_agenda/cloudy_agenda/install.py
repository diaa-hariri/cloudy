def after_migrate():
	from cloudy_agenda import agenda

	agenda.ensure_tables()
