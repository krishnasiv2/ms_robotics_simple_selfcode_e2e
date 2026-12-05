cmake_minimum_required(VERSION 3.8)
project(simple_robot)

find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(geometry_msgs REQUIRED)
find_package(sensor_msgs REQUIRED)

add_executable(obstacle_avoider src/obstacle_avoider.cpp)
target_compile_features(obstacle_avoider PRIVATE cxx_std_17)
target_include_directories(obstacle_avoider PRIVATE include)
ament_target_dependencies(obstacle_avoider rclcpp geometry_msgs sensor_msgs)

install(TARGETS obstacle_avoider DESTINATION lib/${PROJECT_NAME})
install(DIRECTORY launch worlds DESTINATION share/${PROJECT_NAME})

if(BUILD_TESTING)
  find_package(ament_cmake_gtest REQUIRED)
  ament_add_gtest(test_obstacle_avoidance test/test_obstacle_avoidance.cpp)
  target_include_directories(test_obstacle_avoidance PRIVATE include)
  ament_target_dependencies(test_obstacle_avoidance sensor_msgs)
endif()

ament_package()
