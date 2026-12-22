import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  ScrollView,
  SafeAreaView,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { apiClient } from '../../../api/client';

export default function MedicalRecordsScreen() {
  const [timeline, setTimeline] = useState<any[]>([]);
  const [emergencyCard, setEmergencyCard] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const fetchData = async () => {
    try {
      setLoading(true);
      const timeRes = await apiClient.get('/patient/health-timeline');
      setTimeline(timeRes.data || []);
      const emRes = await apiClient.get('/patient/emergency-card');
      setEmergencyCard(emRes.data);
    } catch {
      setTimeline([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchData();
  }, []);

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">
          Medical Records & Timeline
        </Text>
      </View>

      {loading && !refreshing ? (
        <ActivityIndicator
          size="large"
          color="#295255"
          style={{ marginTop: 40 }}
        />
      ) : (
        <ScrollView
          contentContainerStyle={{ padding: 20 }}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                fetchData();
              }}
            />
          }
        >
          {emergencyCard && (
            <View className="bg-white rounded-2xl p-5 mb-6 shadow-sm border border-slate-100">
              <View className="flex-row items-center mb-3">
                <Text className="text-xl mr-2">🚨</Text>
                <Text className="text-lg font-bold text-[#162623]">
                  Emergency Health Summary
                </Text>
              </View>
              <Text className="text-sm text-[#577877] mb-1">
                <Text className="font-semibold text-[#162623]">
                  Blood Group:
                </Text>{' '}
                {emergencyCard.blood_group}
              </Text>
              <Text className="text-sm text-[#577877] mb-1">
                <Text className="font-semibold text-[#162623]">
                  Emergency Contact:
                </Text>{' '}
                {emergencyCard.emergency_contact_name} (
                {emergencyCard.emergency_contact_phone})
              </Text>
              <Text className="text-sm text-[#577877] mb-1">
                <Text className="font-semibold text-[#162623]">Allergies:</Text>{' '}
                {emergencyCard.allergies?.join(', ') || 'None recorded'}
              </Text>
              <Text className="text-sm text-[#577877]">
                <Text className="font-semibold text-[#162623]">
                  Chronic Conditions:
                </Text>{' '}
                {emergencyCard.chronic_conditions?.join(', ') ||
                  'None recorded'}
              </Text>
            </View>
          )}

          <Text className="text-lg font-bold text-[#162623] mb-4">
            Patient Health Timeline
          </Text>
          {!Array.isArray(timeline) || timeline.length === 0 ? (
            <View className="items-center mt-10">
              <Text className="text-3xl mb-2">🕒</Text>
              <Text className="text-base text-[#577877]">
                No health timeline records found.
              </Text>
            </View>
          ) : (
            timeline.map((item, index) => (
              <View
                key={index}
                className="bg-white rounded-2xl p-4 mb-4 shadow-sm border border-slate-100 flex-row"
              >
                <View className="mr-4 pt-1">
                  <Text className="text-xl">📋</Text>
                </View>
                <View className="flex-1">
                  <Text className="text-base font-bold text-[#162623]">
                    {item.title || item.type}
                  </Text>
                  <Text className="text-xs text-[#577877] my-0.5">
                    {new Date(item.timestamp || item.date).toLocaleString()}
                  </Text>
                  <Text className="text-sm text-[#577877] mt-1">
                    {item.description || item.details}
                  </Text>
                </View>
              </View>
            ))
          )}
        </ScrollView>
      )}
    </SafeAreaView>
  );
}
