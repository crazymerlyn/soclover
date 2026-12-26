from django.urls import path
from . import views

urlpatterns = [
    # Pages & PWA
    path('', views.home, name='home'),
    path('daily/', views.daily_view, name='daily_view'),
    path('manifest.json', views.manifest_json, name='manifest_json'),
    path('room/<str:code>/lobby/', views.lobby, name='lobby'),
    path('room/<str:code>/game/', views.game_view, name='game_view'),
    path('room/<str:code>/rejoin/<str:token>/', views.rejoin_player, name='rejoin_player'),

    # Daily & Cron APIs
    path('api/daily/today/', views.daily_today, name='daily_today'),
    path('api/daily/check/', views.daily_check, name='daily_check'),
    path('api/cron/cleanup/', views.cleanup_cron, name='cleanup_cron'),

    # Room APIs
    path('api/<str:code>/settings/', views.update_settings, name='update_settings'),
    path('api/<str:code>/start/', views.start_game, name='start_game'),
    path('api/<str:code>/state/', views.get_state, name='get_state'),
    path('api/<str:code>/submit-clues/', views.submit_clues, name='submit_clues'),
    path('api/<str:code>/unsubmit-clues/', views.unsubmit_clues, name='unsubmit_clues'),
    path('api/<str:code>/update-board/', views.update_board, name='update_board'),
    path('api/<str:code>/toggle-ready/', views.toggle_ready, name='toggle_ready'),
    path('api/<str:code>/submit-guess/', views.submit_guess, name='submit_guess'),
    path('api/<str:code>/next-clover/', views.next_clover, name='next_clover'),
    path('api/<str:code>/play-again/', views.play_again, name='play_again'),
    path('api/<str:code>/react/', views.send_reaction, name='send_reaction'),
    path('api/<str:code>/leave/', views.leave_room, name='leave_room'),
    path('api/<str:code>/transfer-host/<int:player_id>/', views.transfer_host, name='transfer_host'),
    path('api/<str:code>/kick/<int:player_id>/', views.kick_player, name='kick_player'),
]
