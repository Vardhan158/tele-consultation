import React from 'react';
import {
  View,
  Text,
  TouchableOpacity,
  SafeAreaView,
  ScrollView,
  Alert,
} from 'react-native';
import { useAuthStore } from '../../../store/authStore';

export default function SettingsScreen() {
  const logout = useAuthStore(state => state.logout);

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">Settings</Text>
      </View>

      <ScrollView contentContainerStyle={{ padding: 20 }}>
        <View className="bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100">
          <TouchableOpacity
            className="py-3 border-b border-slate-100"
            onPress={() => Alert.alert('Security', 'Biometric login enabled.')}
          >
            <Text className="text-base font-semibold text-[#162623]">
              🔒 Security & Biometrics
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            className="py-3 border-b border-slate-100"
            onPress={() => Alert.alert('Language', 'Language set to English.')}
          >
            <Text className="text-base font-semibold text-[#162623]">
              🌐 Language (English)
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            className="py-3 border-b border-slate-100"
            onPress={() =>
              Alert.alert('Notifications', 'Push notifications enabled.')
            }
          >
            <Text className="text-base font-semibold text-[#162623]">
              🔔 Notification Preferences
            </Text>
          </TouchableOpacity>
          <TouchableOpacity
            className="py-3"
            onPress={() =>
              Alert.alert('Privacy', 'HIPAA & GDPR Compliant data protection.')
            }
          >
            <Text className="text-base font-semibold text-[#162623]">
              🛡️ Privacy & Compliance
            </Text>
          </TouchableOpacity>
        </View>

        <TouchableOpacity
          className="bg-red-50 border border-red-200 rounded-2xl py-4 flex-row justify-center items-center shadow-sm"
          onPress={logout}
        >
          <Text className="text-red-700 font-bold text-lg">🚪 Sign Out</Text>
        </TouchableOpacity>
      </ScrollView>
    </SafeAreaView>
  );
}
