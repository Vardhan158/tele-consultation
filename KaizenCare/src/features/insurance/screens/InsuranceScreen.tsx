import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  ScrollView,
  SafeAreaView,
  TouchableOpacity,
  Alert,
} from 'react-native';
import { apiClient } from '../../../api/client';

export default function InsuranceScreen() {
  const [policies, setPolicies] = useState<any[]>([]);

  const fetchPolicies = async () => {
    try {
      const res = await apiClient
        .get('/patient/insurance/policies')
        .catch(() => ({ data: [] }));
      setPolicies(res.data || []);
    } catch {
      setPolicies([]);
    }
  };

  useEffect(() => {
    fetchPolicies();
  }, []);

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">
          My Insurance & Claims
        </Text>
      </View>

      <ScrollView contentContainerStyle={{ padding: 20 }}>
        {policies.length === 0 ? (
          <View className="bg-white rounded-2xl p-6 shadow-sm border border-slate-100 items-center mb-6">
            <Text className="text-4xl mb-2">🛡️</Text>
            <Text className="text-lg font-bold text-[#162623] mb-1">
              No Insurance Policy Linked
            </Text>
            <Text className="text-sm text-[#577877] text-center mb-4">
              Link your health insurance policy for cashless consultations and
              automated claim submission.
            </Text>
            <TouchableOpacity
              className="bg-[#295255] px-6 py-3 rounded-xl"
              onPress={() =>
                Alert.alert('Insurance', 'Policy linking modal opened.')
              }
            >
              <Text className="text-white font-bold text-base">
                Add Insurance Policy
              </Text>
            </TouchableOpacity>
          </View>
        ) : (
          policies.map((p, index) => (
            <View
              key={index}
              className="bg-white rounded-2xl p-5 mb-4 shadow-sm border border-slate-100"
            >
              <Text className="text-lg font-bold text-[#295255] mb-1">
                {p.provider_name}
              </Text>
              <Text className="text-sm text-[#162623]">
                Policy No: {p.policy_number}
              </Text>
              <Text className="text-sm text-[#577877]">
                Coverage: {p.coverage_type || 'Comprehensive'}
              </Text>
            </View>
          ))
        )}
      </ScrollView>
    </SafeAreaView>
  );
}
