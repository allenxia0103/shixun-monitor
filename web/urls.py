from django.urls import path

from . import views

urlpatterns = [
    path("", views.home, name="home"),
    path("dashboard/", views.dashboard, name="dashboard"),
    path("devices/", views.devices, name="devices"),
    path("alerts/", views.alerts, name="alerts"),
    path("traffic/", views.traffic, name="traffic"),
    path("environment/", views.environment, name="environment"),
    path("personnel/", views.personnel, name="personnel"),
    path("alerts-realtime/", views.alerts_realtime, name="alerts-realtime"),
    path("storage/", views.storage, name="storage"),
    path("gis/", views.gis, name="gis"),
    path("drone/", views.drone, name="drone"),
    path("users/", views.users, name="users"),
    path("system-config/", views.system_config, name="system-config"),
    path("profile/", views.profile, name="profile"),
    path("login/", views.login_view, name="login"),
    path("register/", views.register_view, name="register"),
    path("logout/", views.logout_view, name="logout"),
]
