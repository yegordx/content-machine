# analytics — numbers

`python -m analytics run`. Measures our posts and the account through ScrapeCreators on a schedule that thins out
with the post's age (hourly in the first hours, daily, weekly, then stops); interpolates views at 24 h; alerts when a
post disappears. `report.py` adds yesterday's posts, plan execution and followers to the daily report.
