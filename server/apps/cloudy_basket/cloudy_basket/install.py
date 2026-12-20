def after_migrate():
	from cloudy_basket import basket

	basket.ensure_tables()
