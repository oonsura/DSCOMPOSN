from django.contrib import admin

from .models import (
    ActivityGameApp, ActivityGroup, ActivityGroupMember, ActivityGroupSession,
    CustomGameAction, CustomGameMessage, CustomGameScore, CustomGameSession, CustomGameSubmission,
    FruitBasketGame, FruitBasketParticipant, FruitBasketPlay,
    FruitBasketTable, FruitBasketTeamMessage, FruitBasketTeamVote,
    MasterLogicBoard, MasterLogicGame, MasterLogicGuess,
    PositionXGame, PositionXPlayer, PositionXTable,
    TrophyLineGame, TrophyLineSubmission, TrophyLineTable,
)

admin.site.register(ActivityGroupSession)
admin.site.register(ActivityGroup)
admin.site.register(ActivityGroupMember)
admin.site.register(MasterLogicGame)
admin.site.register(MasterLogicBoard)
admin.site.register(MasterLogicGuess)
admin.site.register(PositionXGame)
admin.site.register(PositionXTable)
admin.site.register(PositionXPlayer)
admin.site.register(TrophyLineGame)
admin.site.register(TrophyLineTable)
admin.site.register(TrophyLineSubmission)
admin.site.register(FruitBasketGame)
admin.site.register(FruitBasketTable)
admin.site.register(FruitBasketParticipant)
admin.site.register(FruitBasketPlay)
admin.site.register(FruitBasketTeamVote)
admin.site.register(FruitBasketTeamMessage)
admin.site.register(ActivityGameApp)
admin.site.register(CustomGameSession)
admin.site.register(CustomGameSubmission)
admin.site.register(CustomGameMessage)
admin.site.register(CustomGameAction)
admin.site.register(CustomGameScore)
