import React, { useEffect, useState } from 'react';
import {
  View,
  Text,
  FlatList,
  SafeAreaView,
  ActivityIndicator,
  RefreshControl,
} from 'react-native';
import { apiClient } from '../../../api/client';
import { Prescription } from '../../../types';

export default function PrescriptionsScreen() {
  const [prescriptions, setPrescriptions] = useState<Prescription[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const fetchPrescriptions = async () => {
    try {
      setLoading(true);
      const res = await apiClient.get(
        '/patient/clinical-outputs/prescriptions',
      );
      setPrescriptions(res.data || []);
    } catch {
      setPrescriptions([]);
    } finally {
      setLoading(false);
      setRefreshing(false);
    }
  };

  useEffect(() => {
    fetchPrescriptions();
  }, []);

  return (
    <SafeAreaView className="flex-1 bg-[#F0F5F7]">
      <View className="p-5 bg-white border-b border-slate-100 shadow-sm">
        <Text className="text-2xl font-bold text-[#162623]">
          My Prescriptions
        </Text>
      </View>

      {loading && !refreshing ? (
        <ActivityIndicator
          size="large"
          color="#295255"
          style={{ marginTop: 40 }}
        />
      ) : (
        <FlatList
          data={prescriptions}
          keyExtractor={item => item.id}
          contentContainerStyle={{ padding: 20 }}
          refreshControl={
            <RefreshControl
              refreshing={refreshing}
              onRefresh={() => {
                setRefreshing(true);
                fetchPrescriptions();
              }}
            />
          }
          ListEmptyComponent={
            <View className="items-center mt-20">
              <Text className="text-4xl mb-2">💊</Text>
              <Text className="text-base text-[#577877] font-medium">
                No prescriptions found.
              </Text>
            </View>
          }
          renderItem={({ item }) => (
            <View className="bg-white rounded-2xl p-5 mb-4 shadow-sm border border-slate-100">
              <Text className="text-lg font-bold text-[#295255] mb-1">
                Dr. {item.doctor_name}
              </Text>
              <Text className="text-xs text-[#577877] mb-3">
                📅 {new Date(item.created_at).toLocaleDateString()}
              </Text>
              <Text className="text-sm font-semibold text-[#162623] mb-3">
                Diagnosis:{' '}
                <Text className="font-normal text-[#577877]">
                  {item.diagnosis}
                </Text>
              </Text>

              <Text className="text-sm font-bold text-[#162623] mb-2">
                Medications:
              </Text>
              {item.medications?.map((med, index) => (
                <View key={index} className="bg-[#F0F5F7] p-3 rounded-xl mb-2">
                  <Text className="text-base font-bold text-[#162623]">
                    • {med.name} ({med.dosage})
                  </Text>
                  <Text className="text-xs text-[#577877] mt-0.5">
                    {med.frequency} • {med.duration}
                  </Text>
                </View>
              ))}
            </View>
          )}
        />
      )}
    </SafeAreaView>
  );
}
