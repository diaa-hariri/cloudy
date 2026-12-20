def after_migrate():
	from cloudy_tempo import tempo

	tempo.ensure_tables()
