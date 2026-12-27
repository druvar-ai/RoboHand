# HandWrite Studio Android - ProGuard / R8 rules
# Keep Room generated implementations and entities
-keep class * extends androidx.room.RoomDatabase
-keep @androidx.room.Entity class *
-dontwarn androidx.room.paging.**

# Keep domain models serialized/persisted cleanly
-keep class com.handwritestudio.app.data.db.** { *; }
-keep class com.handwritestudio.app.domain.profile.** { *; }
-keep class com.handwritestudio.app.domain.model.** { *; }
