# -*- coding: utf-8 -*-
from . import app, energy

energy.install_routes(app)

if __name__ == '__main__':
    app.main()
