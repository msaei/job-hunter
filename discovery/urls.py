from django.urls import path
from . import views

app_name = 'discovery'
urlpatterns = [
    path('', views.listing, name='list'),
    path('profile/', views.profile, name='profile'),
    path('settings/', views.preferences, name='settings'),
    path('search/', views.search, name='search'),
    path('bulk/', views.bulk, name='bulk'),
    path('rescore/', views.rescore, name='rescore'),
    path('runs/<int:pk>/progress/', views.progress, name='progress'),
    path('runs/<int:pk>/retry/', views.retry, name='retry'),
    path('runs/<int:pk>/cancel/', views.cancel, name='cancel'),
    path('<int:pk>/', views.detail, name='detail'),
    path('<int:pk>/save/', views.save, name='save'),
]
