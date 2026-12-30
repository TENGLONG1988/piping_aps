# -*- coding: utf-8 -*-
from . import app, energy, project, project_offshore, project_demand, schedule_config, nesting_studio, stage_planner, perf_hardening

energy.install_routes(app)
project.install_routes(app)
project_offshore.install_routes(app)
project_demand.install_routes(app)
schedule_config.install_routes(app)
nesting_studio.install_routes(app)
stage_planner.install_routes(app)
perf_hardening.install_routes(app)

if __name__ == '__main__':
    app.main()
