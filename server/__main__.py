# -*- coding: utf-8 -*-
from . import app, energy, project, project_offshore, project_demand, perf_hardening

energy.install_routes(app)
project.install_routes(app)
project_offshore.install_routes(app)
project_demand.install_routes(app)
perf_hardening.install_routes(app)

if __name__ == '__main__':
    app.main()
