"""Botni Rasch test moduli bilan ishga tushiradi. main.py o'zgartirilmaydi.

Ishga tushirish:  python run_with_rasch.py
(main.py dagi hamma narsa avvalgidek ishlaydi, ustiga /rtest, /rcreate va boshqa
Rasch buyruqlari qo'shiladi.)
"""
import threading

from telegram.ext import Application

import main
import rasch_test

_original_run_polling = Application.run_polling


def _run_polling_with_rasch(self, *args, **kwargs):
    # Asosiy handlerlar qo'shilib bo'lgach, polling boshlanishidan oldin ulanadi.
    rasch_test.register(
        self,
        db_conn=main.db_conn,
        is_admin=main.is_admin,
        get_user=main.get_user_by_telegram_id,
    )
    return _original_run_polling(self, *args, **kwargs)


Application.run_polling = _run_polling_with_rasch

if __name__ == "__main__":
    main.init_db()
    threading.Thread(target=main.run_flask, daemon=True).start()
    main.run_bot()
