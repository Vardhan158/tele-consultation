import React, { useState } from 'react';
import {
  View,
  Text,
  TextInput,
  TouchableOpacity,
  SafeAreaView,
  KeyboardAvoidingView,
  Platform,
  ScrollView,
  Alert,
  ActivityIndicator,
} from 'react-native';
import { useAuthStore } from '../store/authStore';
import { apiClient } from '../api/client';

export default function AuthScreen() {
  const [isLogin, setIsLogin] = useState(true);
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [fullName, setFullName] = useState('');
  const [phone, setPhone] = useState('');
  const [loading, setLoading] = useState(false);
  const setAuth = useAuthStore(state => state.setAuth);

  const handleSubmit = async () => {
    if (!email || !password) {
      Alert.alert('Error', 'Please enter email and password.');
      return;
    }
    try {
      setLoading(true);
      if (isLogin) {
        const response = await apiClient.post('/api/v1/auth/token', {
          username: email,
          password: password,
        });
        const token = response.data.access_token || response.data.token;
        const profileRes = await apiClient.get('/patient/profile', {
          headers: { Authorization: `Bearer ${token}` },
        });
        await setAuth(token, profileRes.data);
      } else {
        await apiClient.post('/api/v1/auth/register', {
          email,
          password,
          full_name: fullName,
          phone,
          role: 'patient',
        });
        const loginRes = await apiClient.post('/api/v1/auth/token', {
          username: email,
          password: password,
        });
        const token = loginRes.data.access_token || loginRes.data.token;
        await apiClient.post(
          '/patient/profile',
          { full_name: fullName, email, phone },
          { headers: { Authorization: `Bearer ${token}` } },
        );
        const profileRes = await apiClient.get('/patient/profile', {
          headers: { Authorization: `Bearer ${token}` },
        });
        await setAuth(token, profileRes.data);
      }
    } catch (err: any) {
      Alert.alert(
        'Authentication Failed',
        err.message || 'Please check your credentials.',
      );
    } finally {
      setLoading(false);
    }
  };

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <KeyboardAvoidingView
        behavior={Platform.OS === 'ios' ? 'padding' : 'height'}
        className="flex-1"
      >
        <ScrollView
          contentContainerStyle={{
            flexGrow: 1,
            justifyContent: 'center',
            padding: 20,
          }}
        >
          <View className="items-center mb-8">
            <Text className="text-3xl font-bold text-[#295255]">
              Kaizen Care
            </Text>
            <Text className="text-base text-[#577877] mt-1 font-medium">
              Patient Mobile Portal
            </Text>
          </View>

          <View className="bg-white rounded-2xl p-6 shadow-sm border border-slate-100">
            <View className="flex-row mb-6 rounded-xl bg-[#F0F5F7] p-1">
              <TouchableOpacity
                className={`flex-1 py-3 items-center rounded-lg ${
                  isLogin ? 'bg-white shadow-sm' : ''
                }`}
                onPress={() => setIsLogin(true)}
              >
                <Text
                  className={`text-base font-semibold ${
                    isLogin ? 'text-[#295255]' : 'text-[#577877]'
                  }`}
                >
                  Login
                </Text>
              </TouchableOpacity>
              <TouchableOpacity
                className={`flex-1 py-3 items-center rounded-lg ${
                  !isLogin ? 'bg-white shadow-sm' : ''
                }`}
                onPress={() => setIsLogin(false)}
              >
                <Text
                  className={`text-base font-semibold ${
                    !isLogin ? 'text-[#295255]' : 'text-[#577877]'
                  }`}
                >
                  Register
                </Text>
              </TouchableOpacity>
            </View>

            {!isLogin && (
              <>
                <Text className="text-sm font-semibold text-[#162623] mb-2">
                  Full Name
                </Text>
                <TextInput
                  className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
                  placeholder="John Doe"
                  placeholderTextColor="#94a3b8"
                  value={fullName}
                  onChangeText={setFullName}
                />
                <Text className="text-sm font-semibold text-[#162623] mb-2">
                  Phone Number
                </Text>
                <TextInput
                  className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
                  placeholder="+1 234 567 890"
                  placeholderTextColor="#94a3b8"
                  keyboardType="phone-pad"
                  value={phone}
                  onChangeText={setPhone}
                />
              </>
            )}

            <Text className="text-sm font-semibold text-[#162623] mb-2">
              Email Address
            </Text>
            <TextInput
              className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-4"
              placeholder="patient@kaizencare.com"
              placeholderTextColor="#94a3b8"
              autoCapitalize="none"
              keyboardType="email-address"
              value={email}
              onChangeText={setEmail}
            />

            <Text className="text-sm font-semibold text-[#162623] mb-2">
              Password
            </Text>
            <TextInput
              className="bg-[#F0F5F7] border border-slate-200 rounded-xl px-4 py-3.5 text-base text-[#162623] mb-6"
              placeholder="••••••••"
              placeholderTextColor="#94a3b8"
              secureTextEntry
              value={password}
              onChangeText={setPassword}
            />

            <TouchableOpacity
              className="bg-[#295255] rounded-xl py-4 items-center shadow-sm"
              onPress={handleSubmit}
              disabled={loading}
            >
              {loading ? (
                <ActivityIndicator color="#fff" />
              ) : (
                <Text className="text-white text-lg font-semibold">
                  {isLogin ? 'Sign In' : 'Create Account'}
                </Text>
              )}
            </TouchableOpacity>
          </View>
        </ScrollView>
      </KeyboardAvoidingView>
    </SafeAreaView>
  );
}
